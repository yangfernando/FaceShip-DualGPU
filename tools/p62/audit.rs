impl P2Readback {
    // Both calls run on the primary graphics queue. The second runs on the
    // continuation after the worker's transfer and graphics-queue join.
    fn p62_copy(&mut self, device: &ash::Device, cmd: vk::CommandBuffer, targets: &Targets,
                current: usize, merged: bool) -> Result<()> {
        use vk::{AccessFlags2 as A, PipelineStageFlags2 as S};
        let start = self.p62_start.ok_or("P6.2 reference not allocated")?;
        if self.p62_steps != u8::from(merged) || current != (self.trace_frame & 1) as usize {
            return Err("P6.2 unexpected reference order or guide".into());
        }
        let images = [targets.direct.image, targets.shade.image, targets.highlight.image,
                      targets.guide[current].image, targets.motion.image];
        let before = vk::MemoryBarrier2::default()
            .src_stage_mask(S::ALL_COMMANDS).src_access_mask(A::MEMORY_WRITE)
            .dst_stage_mask(S::ALL_TRANSFER).dst_access_mask(A::TRANSFER_READ);
        let after = vk::MemoryBarrier2::default()
            .src_stage_mask(S::ALL_TRANSFER).src_access_mask(A::TRANSFER_READ | A::TRANSFER_WRITE)
            .dst_stage_mask(S::ALL_COMMANDS | S::HOST)
            .dst_access_mask(A::MEMORY_READ | A::MEMORY_WRITE | A::HOST_READ);
        let layers = vk::ImageSubresourceLayers::default()
            .aspect_mask(vk::ImageAspectFlags::COLOR).layer_count(1);
        let first = if merged { 5 } else { 0 };
        unsafe {
            device.cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&[before]));
            for (index, image) in images.into_iter().enumerate() {
                let offset = start + (first + index) as u64 * self.offsets[1];
                let region = vk::BufferImageCopy::default().buffer_offset(offset)
                    .image_subresource(layers).image_extent(self.extent);
                device.cmd_copy_image_to_buffer(cmd, image, vk::ImageLayout::GENERAL,
                                                self.host.buffer, &[region]);
            }
            // Finish reading all five full-frame outputs before poison and
            // partition writes, and publish host writes only after the slot fence.
            device.cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&[after]));
        }
        self.p62_steps += 1;
        Ok(())
    }
}
