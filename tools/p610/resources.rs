// The graphics-slot fence covers this slot's DMA join and continuation.
// Host ring ownership is tracked separately by P3.
struct P610Local {
    d: ash::Device,
    buffer: vk::Buffer,
    memory: vk::DeviceMemory,
    size: u64,
}
impl Drop for P610Local {
    fn drop(&mut self) {
        unsafe {
            self.d.destroy_buffer(self.buffer,None);
            self.d.free_memory(self.memory,None);
        }
    }
}
impl P610Local {
    fn ensure(slot:&mut Option<Self>,gpu:&Gpu,size:u64)->Result<vk::Buffer> {
        if let Some(old)=slot && old.size>=size { return Ok(old.buffer); }
        if size==0 || size>gpu.limits.max_storage_buffer_range as u64 {
            return Err("P6.10 invalid local range".into());
        }
        let families=[gpu.queue_family,gpu.p41_copy.ok_or("P6.10 transfer family missing")?.1];
        let info=vk::BufferCreateInfo::default().usage(B::TRANSFER_SRC|B::TRANSFER_DST|B::STORAGE_BUFFER)
            .size(size).sharing_mode(vk::SharingMode::CONCURRENT).queue_family_indices(&families);
        let d=&gpu.device;
        let mut next=Self {
            d:d.clone(), size, memory:vk::DeviceMemory::null(),
            buffer:unsafe{d.create_buffer(&info,None)}.map_err(err("create P6.10 local"))?
        };
        let req=unsafe{d.get_buffer_memory_requirements(next.buffer)};
        let ty=gpu.memory_type(req.memory_type_bits,M::DEVICE_LOCAL).ok_or("P6.10 device-local storage unavailable")?;
        let alloc=vk::MemoryAllocateInfo::default().allocation_size(req.size).memory_type_index(ty);
        unsafe {
            next.memory=d.allocate_memory(&alloc,None).map_err(err("allocate P6.10 local"))?;
            d.bind_buffer_memory(next.buffer,next.memory,0).map_err(err("bind P6.10 local"))?;
        }
        let output=next.buffer;
        *slot=Some(next);
        Ok(output)
    }
}

#[derive(Default)]
struct P610Slot {
    raw: Option<P610Local>,
    stream: Option<P610Local>, // worker count or primary packet
    received: Option<u64>,
}
struct P610Codec {
    pipeline:P610Pipeline,
    slots:Vec<P610Slot>,
}
impl P610Codec {
    fn get<'a>(slot:&'a mut Option<Self>,gpu:&Gpu)->Result<&'a mut Self> {
        if slot.is_none() {
            *slot=Some(Self {
                pipeline:P610Pipeline::new(gpu)?,
                slots:(0..COUNT*FRAMES_IN_FLIGHT).map(|_|P610Slot::default()).collect()
            });
        }
        Ok(slot.as_mut().unwrap())
    }
    fn around(&self,f:usize,i:usize)->Result<vk::Buffer> {
        self.slots[Self::index(f,i)?].raw.as_ref().map(|b|b.buffer).ok_or_else(||"P6.10 missing around".into())
    }
    fn index(f:usize,i:usize)->Result<usize>{
        if f>=FRAMES_IN_FLIGHT || i>=COUNT {return Err("P6.10 bad codec slot".into());}
        Ok(f*COUNT+i)
    }
    fn pixels(band:(u32,u32),width:u32)->Result<u32>{
        band.1.checked_sub(band.0).and_then(|h|h.checked_mul(width))
            .filter(|&n|n>0 && n<=u32::MAX/16).ok_or_else(||"P6.10 invalid dimensions".into())
    }
    fn barrier(d:&ash::Device,cmd:vk::CommandBuffer,from:S,write:A,to:S,read:A){
        let barriers=[vk::MemoryBarrier2::default().src_stage_mask(from).src_access_mask(write)
            .dst_stage_mask(to).dst_access_mask(read)];
        unsafe{d.cmd_pipeline_barrier2(cmd,&vk::DependencyInfo::default().memory_barriers(&barriers))};
    }
    fn planes(d:&ash::Device,cmd:vk::CommandBuffer,images:&[vk::Image],buf:vk::Buffer,
              band:(u32,u32),width:u32,export:bool)->Result<()> {
        if images.len()!=2 {return Err("P6.10 requires exactly two bounce planes".into());}
        let layer=vk::ImageSubresourceLayers::default().aspect_mask(vk::ImageAspectFlags::COLOR).layer_count(1);
        let height=band.1-band.0;
        for (k,&im) in images.iter().enumerate(){
            let rect=[vk::BufferImageCopy::default().image_subresource(layer)
                .image_offset(vk::Offset3D{x:0,y:band.0 as i32,z:0})
                .image_extent(vk::Extent3D{width,height,depth:1})
                .buffer_offset(k as u64 * width as u64 * height as u64 * 8)];
            unsafe{
                if export {d.cmd_copy_image_to_buffer(cmd,im,vk::ImageLayout::GENERAL,buf,&rect);}
                else {d.cmd_copy_buffer_to_image(cmd,buf,im,vk::ImageLayout::GENERAL,&rect);}
            }
        }
        Ok(())
    }
    #[allow(clippy::too_many_arguments)]
    fn encode(&mut self,gpu:&Gpu,cmd:vk::CommandBuffer,f:usize,i:usize,images:&[vk::Image],
              band:(u32,u32),width:u32,host:vk::Buffer,capacity:u64)->Result<vk::Buffer>{
        let index=Self::index(f,i)?;
        let n=Self::pixels(band,width)?;
        let bytes=n as u64*16;
        let worst=p610_bytes(n as u64,n as u64*2)?;
        if !gpu.p2_worker || capacity<worst {return Err("P6.10 undersized export".into());}
        let slot=&mut self.slots[index];
        // Allocate for the high-water mark to avoid churn as the split moves.
        let raw=P610Local::ensure(&mut slot.raw,gpu,capacity.min(gpu.limits.max_storage_buffer_range as u64))?;
        let counter=P610Local::ensure(&mut slot.stream,gpu,4)?;
        let d=&gpu.device;
        Self::barrier(d,cmd,S::COMPUTE_SHADER,A::SHADER_WRITE,S::ALL_TRANSFER,A::TRANSFER_READ);
        let initial=if crate::renderer::p610_hybrid(){n}else{0};
        unsafe{d.cmd_fill_buffer(cmd,counter,0,4,initial)};
        Self::planes(d,cmd,images,raw,band,width,true)?;
        Self::barrier(d,cmd,S::ALL_TRANSFER,A::TRANSFER_WRITE,S::COMPUTE_SHADER,A::SHADER_READ|A::SHADER_WRITE);
        self.pipeline.record(cmd,index,(raw,bytes),(host,worst),counter,n)?;
        Self::barrier(d,cmd,S::COMPUTE_SHADER|S::ALL_TRANSFER,A::SHADER_WRITE|A::TRANSFER_WRITE,S::HOST|S::ALL_TRANSFER,A::HOST_READ|A::TRANSFER_READ);
        Ok(counter)
    }
    #[allow(clippy::too_many_arguments)]
    fn receive(&mut self,gpu:&Gpu,cmd:vk::CommandBuffer,f:usize,i:usize,host:vk::Buffer,
               bytes:u64,capacity:u64)->Result<()> {
        let slot=&mut self.slots[Self::index(f,i)?];
        if gpu.p2_worker || bytes>capacity || bytes<24 || bytes%8!=0 || slot.received.is_some() {
            return Err("P6.10 invalid or duplicate import".into());
        }
        let buf=P610Local::ensure(&mut slot.stream,gpu,capacity)?;
        let region=[vk::BufferCopy::default().size(bytes)];
        unsafe{gpu.device.cmd_copy_buffer(cmd,host,buf,&region)};
        slot.received=Some(bytes);
        Ok(())
    }
    #[allow(clippy::too_many_arguments)]
    fn decode(&mut self,gpu:&Gpu,cmd:vk::CommandBuffer,f:usize,i:usize,images:&[vk::Image],
              band:(u32,u32),width:u32)->Result<()>{
        let index=Self::index(f,i)?;
        let slot=&mut self.slots[index];
        let n=Self::pixels(band,width)?;
        let bytes=slot.received.take().ok_or("P6.10 missing import")?;
        let stream=slot.stream.as_ref().ok_or("P6.10 missing stream")?;
        if gpu.p2_worker || bytes<p610_bytes(n.into(),0)? || bytes>p610_bytes(n.into(),n as u64*2)? {
            return Err("P6.10 bad packet extent".into());
        }
        let raw=P610Local::ensure(&mut slot.raw,gpu,stream.size)?;
        self.pipeline.record(cmd,index,(raw,n as u64*16),(stream.buffer,bytes),vk::Buffer::null(),n)?;
        Self::barrier(&gpu.device,cmd,S::COMPUTE_SHADER,A::SHADER_WRITE,S::ALL_TRANSFER,A::TRANSFER_READ);
        Self::planes(&gpu.device,cmd,images,raw,band,width,false)?;
        Self::barrier(&gpu.device,cmd,S::ALL_TRANSFER,A::TRANSFER_WRITE,S::ALL_COMMANDS,A::MEMORY_READ|A::MEMORY_WRITE);
        Ok(())
    }
}

#[cfg(test)]
mod p610_resource_tests {
    use super::*;
    #[test]
    fn bounded_slots_and_geometry() {
        assert!(P610Codec::pixels((20,19),1).is_err());
        assert!(P610Codec::pixels((1,1),20).is_err());
        assert!(P610Codec::pixels((0,u32::MAX),32).is_err());
        assert_eq!(P610Codec::pixels((2,542),3840).unwrap(),2073600);
        assert!(P610Codec::index(FRAMES_IN_FLIGHT,0).is_err());
        assert!(P610Codec::index(0,COUNT).is_err());
    }
}
