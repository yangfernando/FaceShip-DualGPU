// One compute pipeline per endpoint. Descriptor lifetimes follow the
// renderer frame slot (f*COUNT+i), independently of the host transport ring.
struct P610Pipeline {
    d: ash::Device,
    worker: bool,
    max_range: u64,
    grid_limit: [u32;2],
    set_layout: vk::DescriptorSetLayout,
    pool: vk::DescriptorPool,
    sets: Vec<vk::DescriptorSet>,
    layout: vk::PipelineLayout,
    pipeline: vk::Pipeline,
}

impl Drop for P610Pipeline {
    fn drop(&mut self) {
        // The owner drains pending work before releasing either endpoint.
        // Null initialization also covers any error during construction.
        unsafe {
            if self.pipeline != vk::Pipeline::null() { self.d.destroy_pipeline(self.pipeline,None); }
            if self.pool != vk::DescriptorPool::null() { self.d.destroy_descriptor_pool(self.pool,None); }
            if self.layout != vk::PipelineLayout::null() { self.d.destroy_pipeline_layout(self.layout,None); }
            if self.set_layout != vk::DescriptorSetLayout::null() {
                self.d.destroy_descriptor_set_layout(self.set_layout,None);
            }
        }
    }
}

impl P610Pipeline {
    fn new(gpu:&Gpu) -> Result<Self> {
        let limits = &gpu.limits;
        if limits.max_compute_work_group_invocations < 128 || limits.max_compute_work_group_size[0] < 128
            || limits.max_compute_shared_memory_size < 96 || limits.max_push_constants_size < 8 {
            return Err("P6.10 unsupported compute limits".into());
        }
        let d = &gpu.device;
        let mut out = Self {
            d:d.clone(), worker:gpu.p2_worker,
            max_range:u64::from(limits.max_storage_buffer_range),
            grid_limit:[limits.max_compute_work_group_count[0],limits.max_compute_work_group_count[1]],
            set_layout:vk::DescriptorSetLayout::null(), pool:vk::DescriptorPool::null(),
            sets:Vec::new(), layout:vk::PipelineLayout::null(), pipeline:vk::Pipeline::null(),
        };
        let stage = vk::ShaderStageFlags::COMPUTE;
        let storage = vk::DescriptorType::STORAGE_BUFFER;
        // Decode has no static use of binding 2 and requires no counter.
        let count = if out.worker { 3 } else { 2 };
        let bindings = [0u32,1,2].map(|i| vk::DescriptorSetLayoutBinding::default()
            .binding(i).descriptor_type(storage).descriptor_count(1).stage_flags(stage));
        let set_info = vk::DescriptorSetLayoutCreateInfo::default().bindings(&bindings[..count]);
        out.set_layout = unsafe { d.create_descriptor_set_layout(&set_info,None) }
            .map_err(err("create P6.10 set layout"))?;

        let layouts = [out.set_layout; FRAMES_IN_FLIGHT*COUNT];
        let size = [vk::DescriptorPoolSize { ty:storage, descriptor_count:(layouts.len()*count) as u32 }];
        let pool_info = vk::DescriptorPoolCreateInfo::default()
            .max_sets(layouts.len() as u32).pool_sizes(&size);
        out.pool = unsafe { d.create_descriptor_pool(&pool_info,None) }
            .map_err(err("create P6.10 descriptor pool"))?;
        let allocation = vk::DescriptorSetAllocateInfo::default()
            .descriptor_pool(out.pool).set_layouts(&layouts);
        out.sets = unsafe { d.allocate_descriptor_sets(&allocation) }
            .map_err(err("allocate P6.10 descriptor sets"))?;

        let pushed = [vk::PushConstantRange::default().stage_flags(stage).size(8)];
        let layout_info = vk::PipelineLayoutCreateInfo::default()
            .set_layouts(&layouts[..1]).push_constant_ranges(&pushed);
        out.layout = unsafe { d.create_pipeline_layout(&layout_info,None) }
            .map_err(err("create P6.10 pipeline layout"))?;
        let binary = include_bytes!("../shaders/p610.spv");
        let code = ash::util::read_spv(&mut std::io::Cursor::new(binary))
            .map_err(|e|format!("P6.10 invalid shader: {e}"))?;
        let shader = unsafe {
            d.create_shader_module(&vk::ShaderModuleCreateInfo::default().code(&code),None)
        }.map_err(err("create P6.10 shader"))?;
        let entry = if out.worker { c"p610_encode" } else { c"p610_decode" };
        let compute = vk::PipelineShaderStageCreateInfo::default().stage(stage).module(shader).name(entry);
        let info = [vk::ComputePipelineCreateInfo::default().stage(compute).layout(out.layout)];
        let made = unsafe { d.create_compute_pipelines(vk::PipelineCache::null(),&info,None) };
        unsafe { d.destroy_shader_module(shader,None); }
        out.pipeline = match made {
            Ok(pipelines) => pipelines[0],
            Err((partial,e)) => {
                for p in partial {
                    if p != vk::Pipeline::null() { unsafe { d.destroy_pipeline(p,None); } }
                }
                return Err(err("create P6.10 compute pipeline")(e));
            }
        };
        Ok(out)
    }

    // Capacities are byte sizes, but the atomic count and payload offsets
    // are in 8-byte units. A decoder may receive just the populated prefix.
    fn geometry(worker:bool,n:u32,raw:u64,packed:u64,limit:u64,grid:[u32;2])
        -> Result<(u64,u64,u32,[u32;2])>
    {
        let bytes = u64::from(n)*16;
        let header = 8+16*u64::from(n.div_ceil(32));
        let worst = header+bytes;
        let used = worst.min(packed);
        if n==0 || bytes>raw || bytes>limit || (worker && packed<worst)
            || used<header || used>limit || used%8!=0 || grid.contains(&0)
            || worst>u64::from(u32::MAX) {
            return Err(format!("P6.10 invalid storage n={n} raw={raw} packed={packed} limit={limit}"));
        }
        let groups = n.div_ceil(128);
        let y = groups.div_ceil(grid[0]);
        if y>grid[1] { return Err("P6.10 compute grid exceeds device limits".into()); }
        let x = groups.div_ceil(y);
        Ok((bytes,used,((used-header)/8) as u32,[x,y]))
    }

    // The caller seeds the worker counter (zero for sparse, n for hybrid),
    // supplies all dependencies and only reuses retired frame slots.
    fn record(&self,cmd:vk::CommandBuffer,index:usize,raw:(vk::Buffer,u64),
              packed:(vk::Buffer,u64),counter:vk::Buffer,n:u32) -> Result<()> {
        let set = *self.sets.get(index).ok_or("P6.10 invalid descriptor slot")?;
        if cmd==vk::CommandBuffer::null() || raw.0==vk::Buffer::null()
            || packed.0==vk::Buffer::null() || raw.0==packed.0
            || self.worker && (counter==vk::Buffer::null() || counter==raw.0 || counter==packed.0) {
            return Err("P6.10 missing or aliased codec resources".into());
        }
        let (raw_bytes,stream_bytes,capacity,[x,y]) =
            Self::geometry(self.worker,n,raw.1,packed.1,self.max_range,self.grid_limit)?;
        let hybrid = crate::renderer::p610_hybrid();
        if hybrid && capacity < n {
            return Err("P6.10 truncated hybrid around plane".into());
        }
        // The byte range fits u32, so its count of 8-byte entries never
        // uses bit 31. This mode bit is private to the push constants.
        let capacity = capacity | (u32::from(hybrid) << 31);
        let buffers = [
            vk::DescriptorBufferInfo { buffer:raw.0, offset:0, range:raw_bytes },
            vk::DescriptorBufferInfo { buffer:packed.0, offset:0, range:stream_bytes },
            vk::DescriptorBufferInfo { buffer:counter, offset:0, range:4 },
        ];
        let writes = [0usize,1,2].map(|i|vk::WriteDescriptorSet::default().dst_set(set)
            .dst_binding(i as u32).descriptor_type(vk::DescriptorType::STORAGE_BUFFER)
            .buffer_info(std::slice::from_ref(&buffers[i])));
        let count = if self.worker { 3 } else { 2 };
        let mut constants = [0u8;8];
        constants[..4].copy_from_slice(&n.to_ne_bytes());
        constants[4..].copy_from_slice(&capacity.to_ne_bytes());
        unsafe {
            self.d.update_descriptor_sets(&writes[..count],&[]);
            self.d.cmd_bind_pipeline(cmd,vk::PipelineBindPoint::COMPUTE,self.pipeline);
            self.d.cmd_bind_descriptor_sets(cmd,vk::PipelineBindPoint::COMPUTE,self.layout,0,&[set],&[]);
            self.d.cmd_push_constants(cmd,self.layout,vk::ShaderStageFlags::COMPUTE,0,&constants);
            self.d.cmd_dispatch(cmd,x,y,1);
        }
        Ok(())
    }
}

#[cfg(test)]
mod p610_codec_tests {
    use super::*;

    #[test]
    fn descriptor_lengths_and_padded_dispatch() {
        for n in [1u32,31,32,33,127,128,129,3840*540,7680*1251] {
            let raw = u64::from(n)*16;
            let header = 8+16*u64::from(n.div_ceil(32));
            let full = raw+header;
            let geometry = |worker,cap,limit| P610Pipeline::geometry(worker,n,raw,cap,limit,[65535,65535]);
            let (r,p,slots,[x,y]) = geometry(true,full+4096,full).unwrap();
            assert_eq!((r,p,slots),(raw,full,2*n));
            assert!(x<=65535 && y<=65535 && x*y>=n.div_ceil(128));
            assert_eq!(geometry(false,header,full).unwrap().2,0);
            assert_eq!(geometry(false,header+8,full).unwrap().2,1);
            assert!(geometry(true,full-8,full).is_err());
            assert!(geometry(true,full,full-1).is_err());
            assert!(geometry(false,header-8,full).is_err());
            assert!(geometry(false,header+1,full).is_err());
        }
        assert!(P610Pipeline::geometry(true,0,0,8,1024,[1,1]).is_err());
        assert!(P610Pipeline::geometry(true,129,4096,4096,4096,[1,1]).is_err());
        assert!(P610Pipeline::geometry(true,u32::MAX,u64::MAX,u64::MAX,u32::MAX as u64,[65535,65535]).is_err());
    }
}
