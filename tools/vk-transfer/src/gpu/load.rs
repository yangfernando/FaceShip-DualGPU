use super::*;
use std::time::Instant;

pub const LOAD_GROUPS: u32 = 16_384;
const BYTES: u64 = LOAD_GROUPS as u64 * 4;

fn reference(group: u32, serial: u32, rounds: u32) -> u32 {
    let mut sum = 0u32;
    for tid in group * 64..(group + 1) * 64 {
        let mut x = tid.wrapping_mul(0x9e3779b9).wrapping_add(serial);
        for i in 0..rounds {
            x = (x ^ (x >> 13)).wrapping_mul(0x85ebca6b);
            x = (x ^ (x >> 16)).wrapping_mul(1664525).wrapping_add(i);
        }
        sum = sum.wrapping_add(x);
    }
    sum
}

impl Gpu {
    pub(super) unsafe fn setup_load(&mut self) -> Result<()> {
        // Separate descriptor set and storage. The load shader only uses binding 2.
        let buf = self.create_buffer(BYTES, B::STORAGE_BUFFER, false)?;
        self.sums = self.bind(buf, BYTES, None)?;
        let d = &self.d;
        self.load_set = d.allocate_descriptor_sets(
            &vk::DescriptorSetAllocateInfo::default()
                .descriptor_pool(self.descriptors)
                .set_layouts(&[self.set_layout]),
        )?[0];
        let info = [vk::DescriptorBufferInfo::default()
            .buffer(self.sums.handle)
            .range(BYTES)];
        d.update_descriptor_sets(
            &[vk::WriteDescriptorSet::default()
                .dst_set(self.load_set)
                .dst_binding(2)
                .descriptor_type(vk::DescriptorType::STORAGE_BUFFER)
                .buffer_info(&info)],
            &[],
        );
        let bytes = include_bytes!(concat!(env!("OUT_DIR"), "/load.spv"));
        let code = ash::util::read_spv(&mut std::io::Cursor::new(bytes))?;
        self.load_module =
            d.create_shader_module(&vk::ShaderModuleCreateInfo::default().code(&code), None)?;
        let stage = vk::PipelineShaderStageCreateInfo::default()
            .stage(vk::ShaderStageFlags::COMPUTE)
            .module(self.load_module)
            .name(c"load_work");
        let info = vk::ComputePipelineCreateInfo::default()
            .stage(stage)
            .layout(self.layout);
        self.pipelines.push(
            d.create_compute_pipelines(vk::PipelineCache::null(), &[info], None)
                .map_err(|(_, err)| err)?[0],
        );
        Ok(())
    }

    // Phase boundaries stay outside the measured submit-to-fence interval.
    pub unsafe fn record_load(&self, a: &Args, serial: u32) -> Result<()> {
        let cmd = self.begin(self.cmds.len() - 1)?;
        let d = &self.d;
        if a.verify {
            let group = serial % LOAD_GROUPS;
            let sample = self.sums.data.cast::<u32>().add(group as usize);
            sample.write_unaligned(!reference(group, serial, a.overlap));
            self.sums.write(self)?;
        }
        self.barrier(
            cmd,
            S::HOST | S::COMPUTE_SHADER,
            A::HOST_WRITE | A::SHADER_WRITE,
            S::COMPUTE_SHADER,
            A::SHADER_WRITE,
        );
        d.cmd_bind_pipeline(cmd, vk::PipelineBindPoint::COMPUTE, self.pipelines[2]);
        d.cmd_bind_descriptor_sets(
            cmd,
            vk::PipelineBindPoint::COMPUTE,
            self.layout,
            0,
            &[self.load_set],
            &[],
        );
        let constants = [serial, a.overlap, 0];
        d.cmd_push_constants(
            cmd,
            self.layout,
            vk::ShaderStageFlags::COMPUTE,
            0,
            std::slice::from_raw_parts(constants.as_ptr().cast(), 12),
        );
        d.cmd_dispatch(cmd, LOAD_GROUPS, 1, 1);
        self.barrier(
            cmd,
            S::COMPUTE_SHADER,
            A::SHADER_WRITE,
            S::HOST,
            A::HOST_READ,
        );
        d.end_command_buffer(cmd)?;
        Ok(())
    }

    pub unsafe fn launch_load(&mut self) -> Result<()> {
        let queue = self.load_queue.context("missing secondary queue")?;
        self.submit_to(self.cmds.len() - 1, queue)
    }

    pub unsafe fn finish_load(&mut self, a: &Args, serial: u32) -> Result<Instant> {
        self.wait(self.cmds.len() - 1)?;
        let end = Instant::now();
        if a.verify {
            self.sums.read(self)?;
            let group = serial % LOAD_GROUPS;
            let actual = self
                .sums
                .data
                .cast::<u32>()
                .add(group as usize)
                .read_unaligned();
            ensure!(
                actual == reference(group, serial, a.overlap),
                "load verification failed serial={serial} group={group}"
            );
        }
        Ok(end)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn select_distinct_compute_family() {
        let family = |flags, count| {
            vk::QueueFamilyProperties::default()
                .queue_flags(flags)
                .queue_count(count)
        };
        use vk::QueueFlags as Q;
        let mut families = vec![
            family(Q::COMPUTE | Q::GRAPHICS, 4),
            family(Q::TRANSFER, 2),
            family(Q::COMPUTE | Q::GRAPHICS, 2),
            family(Q::COMPUTE, 0),
        ];
        assert!(async_family(&families, 0).is_err());
        families.push(family(Q::COMPUTE | Q::TRANSFER, 1));
        assert_eq!(async_family(&families, 0).unwrap(), 4);
        assert!(async_family(&families, 4).is_err());
    }
    #[test]
    fn load_reference() {
        assert_ne!(reference(0, 0, 1), reference(0, 0, 2));
        assert_ne!(reference(0, 2, 1), reference(1, 2, 1));
        assert_ne!(reference(0, 0, 1), reference(0, 1, 1));
    }
}
