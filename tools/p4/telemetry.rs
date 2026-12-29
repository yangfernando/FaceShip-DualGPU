// Included in trace.rs only in the P4 archive.
pub(crate) fn p4_sample(draw: u32) -> Result<u32> {
    static BASE: std::sync::OnceLock<Result<u32>> = std::sync::OnceLock::new();
    let base = BASE.get_or_init(|| {
        let Some(v) = std::env::var_os("SB4_P4_SEED") else { return Ok(1) };
        v.to_str().and_then(|v| v.parse::<u32>().ok()).ok_or_else(|| "invalid SB4_P4_SEED".to_owned())
    }).as_ref().map_err(Clone::clone)?;
    base.checked_add(draw).ok_or_else(|| "P4 sample counter overflow".into())
}

fn p4_audit(block: u32, draw: u32, worker: bool) -> bool {
    !worker && block == 1 && draw == 0 && std::env::var("SB4_P4_AUDIT").as_deref() == Ok("1")
}

impl Tracer {
    // Called only after both active queues' last submitted renderer fences signal,
    // while the completed mode is still current. P2 timestamps then keep their
    // original labels even when the next mode disables all worker activity.
    pub(crate) fn p4_stage_end(&mut self, gpu: &Gpu) -> Result<()> {
        self.p2_drain_timestamps(gpu);
        if self.p2_readback.iter().any(Option::is_some) {
            return Err("P4 unexpected P2 readback at mode boundary".into());
        }
        let t = self.p4.as_mut().ok_or("P4 no trace before mode boundary")?;
        for slot in 0..FRAMES_IN_FLIGHT {
            t.retire(gpu, slot)?;
        }
        if t.capture.is_some() || !t.last.is_some_and(|tag| tag.block == 3 && tag.trace == self.frame) {
            return Err("P4 unfinished capture or trace sequence".into());
        }
        // Restart the per-mode ordinal only. Keep the actual tracer serial, resource
        // identity and geometry checks active across all three modes.
        t.last = None;
        if let Some(timer) = self.timer.as_mut() {
            // Legacy 240-sample statistics are not used in P4. Discard any tail
            // instead of mixing pre-switch samples into the next control.
            timer.written.fill(false);
            timer.taken.clear();
        }
        Ok(())
    }
}

#[derive(Clone, Copy)]
struct P4Tag {
    seq: u64,
    block: u32,
    draw: u32,
    trace: u64,
}

struct P4Telemetry {
    pool: vk::QueryPool,
    pending: [Option<P4Tag>; FRAMES_IN_FLIGHT],
    last: Option<P4Tag>,
    geometry: Option<(u64, u32)>,
    frozen: Option<(u64, u64, u64)>,
    capture: Option<P4Capture>,
}

impl P4Telemetry {
    fn new(gpu: &Gpu) -> Result<Self> {
        if !(1..=64).contains(&gpu.timestamp_bits) || !(gpu.limits.timestamp_period > 0.0) {
            return Err("P4 needs graphics queue timestamps".into());
        }
        let info = vk::QueryPoolCreateInfo::default().query_type(vk::QueryType::TIMESTAMP)
            .query_count(4 * FRAMES_IN_FLIGHT as u32);
        let pool = unsafe { gpu.device.create_query_pool(&info, None) }
            .map_err(vk_err("create P4 timestamp pool"))?;
        Ok(Self { pool, pending: [None; FRAMES_IN_FLIGHT], last: None,
                  geometry: None, frozen: None, capture: None })
    }

    fn mark(&self, gpu: &Gpu, cmd: vk::CommandBuffer, f: usize, n: u32) {
        unsafe {
            gpu.device.cmd_write_timestamp2(cmd, vk::PipelineStageFlags2::ALL_COMMANDS,
                                            self.pool, f as u32 * 4 + n);
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn start(&mut self, gpu: &Gpu, cmd: vk::CommandBuffer, f: usize, index: (u32,u32),
             trace: u64, scene: &Scene, records: &[u8], c: &Constants) -> Result<()> {
        use std::hash::{Hash, Hasher};
        let (block, draw) = index;
        if let Some(last) = self.last {
            if trace != last.trace + 1 || !((block == last.block && draw == last.draw + 1)
                    || (block == last.block + 1 && draw == 0)) {
                return Err("P4 repeated, skipped or untagged trace".into());
            }
        } else if draw != 0 || block > 1 {
            return Err("P4 first trace did not start a block".into());
        }
        if let Some(source) = scene.p4_source {
            if self.geometry.replace(source).is_some_and(|was| was != source) {
                return Err("P4 frozen draw stream changed".into());
            }
        }
        let (geometry, draws) = self.geometry.ok_or("P4 missing geometry snapshot")?;
        let reset = c.flags & (1 << 24) != 0;
        if reset != (draw == 0) || draws == 0 || c.corners < 3 || c.records == 0 ||
           c.width == 0 || c.height == 0 || !matches!(c.rate, 1 | 2) ||
           c.jitter != [0.0; 2] || c.jitter_before != [0.0; 2] {
            return Err(format!("P4 frame or history mismatch block={block} draw={draw} reset={reset}"));
        }
        // The layout is the existing repr(C) push layout. Normalize only the
        // changing sample index, phase and explicit first-draw history bit.
        let mut static_c = *c;
        static_c.frame = 0;
        static_c.phase = 0;
        static_c.flags &= !(1 << 24);
        let mut h = std::collections::hash_map::DefaultHasher::new();
        (geometry, draws, scene.parts, scene.views.len(), scene.samplers.len()).hash(&mut h);
        h.write(records);
        const _: () = assert!(std::mem::size_of::<Constants>() == 128);
        h.write(unsafe { std::slice::from_raw_parts((&static_c as *const Constants).cast(), 128) });
        let signature = h.finish();
        let stamp = (scene.p2_game_frame, scene.p2_resources, signature);
        if self.frozen.replace(stamp).is_some_and(|was| was != stamp) {
            return Err(format!("P4 frozen scene changed block={block} draw={draw} stamp={stamp:?}"));
        }
        let seq = self.last.map_or(1, |tag| tag.seq + 1);
        let tag = P4Tag {seq, block, draw, trace};
        self.last = Some(tag);
        let audit = p4_audit(block, draw, gpu.p2_worker);
        if audit {
            self.capture = Some(P4Capture::new(gpu, c, f)?);
        }
        self.pending[f] = Some(tag);
        unsafe { gpu.device.cmd_reset_query_pool(cmd, self.pool, f as u32 * 4, 4) };
        self.mark(gpu, cmd, f, 0);
        eprintln!("[p4-trace] seq={seq} block={block} draw={draw} game_frame={} trace_frame={trace} worker={} pci={} slot={f} width={} rows={} rate={} phase={} paths={} bounces={} records={} corners={} draws={draws} resources={} signature={signature:016x} geometry={geometry:016x} seed={} audit={} history_reset={}",
            scene.p2_game_frame, gpu.p2_worker as u8, gpu.p2_pci, c.width, c.height,
            c.rate, c.phase, c.paths, c.bounces, c.records, c.corners, scene.p2_resources,
            c.frame, audit as u8, reset as u8);
        Ok(())
    }

    fn retire(&mut self, gpu: &Gpu, slot: usize) -> Result<()> {
        let Some(P4Tag{seq,block,draw,trace}) = self.pending[slot].take() else { return Ok(()) };
        let mut ticks = [0u64; 4];
        unsafe { gpu.device.get_query_pool_results(self.pool, slot as u32 * 4, &mut ticks,
                                                  vk::QueryResultFlags::TYPE_64) }
            .map_err(vk_err("read completed P4 timestamps"))?;
        let bits = gpu.timestamp_bits;
        let mask = u64::MAX >> (64 - bits);
        let ns = f64::from(gpu.limits.timestamp_period);
        let us = |i: usize| (ticks[i + 1].wrapping_sub(ticks[i]) & mask) as f64 * ns / 1000.0;
        eprintln!("[p4-gpu] seq={seq} block={block} draw={draw} trace_frame={trace} worker={} pci={} slot={slot} bits={bits} period_ns={ns} tick0={} tick1={} tick2={} tick3={} pre_us={:.6} bounce_us={:.6} post_us={:.6}",
            gpu.p2_worker as u8, gpu.p2_pci, ticks[0], ticks[1], ticks[2], ticks[3], us(0), us(1), us(2));
        if self.capture.as_ref().is_some_and(|c| c.slot == slot) {
            let mut capture = self.capture.take().unwrap();
            let checked = capture.report(seq, block, draw);
            gpu.destroy_host_buffer(&mut capture.buffer);
            checked?;
        }
        Ok(())
    }
}

struct P4Capture {
    slot: usize,
    buffer: HostBuffer,
    extent: vk::Extent3D,
    plane: u64,
}

impl P4Capture {
    fn new(gpu: &Gpu, c: &Constants, slot: usize) -> Result<Self> {
        let extent = vk::Extent3D { width: c.width.div_ceil(c.rate), height: c.height.div_ceil(c.rate), depth: 1 };
        if extent.width > 3840 || extent.height > 2600 {
            return Err("P4 capture size beyond the audit budget".into());
        }
        let plane = u64::from(extent.width) * u64::from(extent.height) * 8;
        Ok(Self { slot, buffer: gpu.create_host_buffer(2 * plane, vk::BufferUsageFlags::TRANSFER_DST)?, extent, plane })
    }

    fn copy(&self, gpu: &Gpu, cmd: vk::CommandBuffer, targets: &Targets) {
        use vk::{AccessFlags2 as A, PipelineStageFlags2 as S};
        let barrier = |src, access, dst, visible| {
            let memory = [vk::MemoryBarrier2::default().src_stage_mask(src).src_access_mask(access)
                          .dst_stage_mask(dst).dst_access_mask(visible)];
            unsafe { gpu.device.cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&memory)) };
        };
        barrier(S::ALL_COMMANDS, A::MEMORY_WRITE, S::ALL_TRANSFER, A::TRANSFER_READ);
        for (i, image) in [targets.around.image, targets.specular.image].into_iter().enumerate() {
            let copy = [vk::BufferImageCopy::default().buffer_offset(self.plane * i as u64)
                .image_subresource(vk::ImageSubresourceLayers::default()
                    .aspect_mask(vk::ImageAspectFlags::COLOR).layer_count(1)).image_extent(self.extent)];
            unsafe { gpu.device.cmd_copy_image_to_buffer(cmd, image, vk::ImageLayout::GENERAL,
                                                         self.buffer.buffer, &copy) };
        }
        barrier(S::ALL_TRANSFER, A::TRANSFER_READ | A::TRANSFER_WRITE, S::HOST | S::ALL_COMMANDS,
                A::HOST_READ | A::MEMORY_READ | A::MEMORY_WRITE);
    }

    fn report(&self, seq: u64, block: u32, draw: u32) -> Result<()> {
        use std::hash::Hasher;
        let data = self.buffer.read(self.plane as usize * 2);
        if data.len() != self.plane as usize * 2 { return Err("short P4 readback".into()); }
        let (diffuse, gloss) = data.split_at(self.plane as usize);
        let digest = |bytes: &[u8]| {
            let mut h = std::collections::hash_map::DefaultHasher::new();
            h.write(bytes);
            h.finish()
        };
        let (mut hits, mut nonzero) = (0u64, 0u64);
        for (a, b) in diffuse.chunks_exact(8).zip(gloss.chunks_exact(8)) {
            let mut visible = false;
            for rgba in [a, b] {
                for (i, lane) in rgba.chunks_exact(2).enumerate() {
                    let value = u16::from_le_bytes([lane[0], lane[1]]);
                    if value & 0x7c00 == 0x7c00 || value == 0xfbff {
                        return Err("P4 nonfinite or unwritten sample".into());
                    }
                    visible |= i < 3 && value & 0x7fff != 0;
                }
            }
            hits += u64::from(a[6..8] == [0, 0x3c]); // around.a = 1 for a valid primary hit.
            nonzero += u64::from(visible);
        }
        if hits == 0 || nonzero == 0 { return Err("P4 empty GI capture".into()); }
        eprintln!("[p4-audit] seq={seq} block={block} draw={draw} width={} height={} pixels={} hits={hits} nonzero={nonzero} around={:016x} specular={:016x}",
            self.extent.width, self.extent.height, self.plane / 8, digest(diffuse), digest(gloss));
        Ok(())
    }
}
