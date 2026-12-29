// P4.1 keeps each endpoint's transfer queue, synchronization and timestamp
// resources local to that device. The host-page ring still uses P3 fences.
const P41_STRIDE: usize = COUNT * 4;

#[derive(Clone, Copy)]
struct DmaTag {
    key: Key,
    mode: u32,
    segments: usize,
    bytes: u64,
    stamps: usize,
}

struct Dma {
    d: ash::Device,
    queue: vk::Queue,
    family: u32,
    graphics_family: u32,
    worker: bool,
    pool: vk::CommandPool,
    commands: Vec<vk::CommandBuffer>,
    semaphores: Vec<vk::Semaphore>,
    queries: vk::QueryPool,
    pending: [Option<DmaTag>; FRAMES_IN_FLIGHT],
    period: f64,
    bits: u32,
    pci: String,
}

impl Drop for Dma {
    fn drop(&mut self) {
        unsafe {
            self.d.destroy_command_pool(self.pool, None);
            for &s in &self.semaphores {
                self.d.destroy_semaphore(s, None);
            }
            self.d.destroy_query_pool(self.queries, None);
        }
    }
}

fn p41_async(mode: u32, worker: bool) -> bool {
    mode == 2 || (mode == 1 && !worker)
}

impl Dma {
    fn new(gpu: &Gpu) -> Result<Self> {
        let (queue, family, valid) = gpu.p41_copy.ok_or("P4.1 transfer queue missing")?;
        let bits = valid.min(gpu.timestamp_bits);
        let period = f64::from(gpu.limits.timestamp_period);
        if family == gpu.queue_family
            || queue == gpu.queue
            || queue == vk::Queue::null()
            || !(1..=64).contains(&bits)
            || !period.is_finite()
            || period <= 0.0
        {
            return Err("P4.1 requires two distinct queues with valid timestamps".into());
        }
        let mut me = Self {
            d: gpu.device.clone(),
            queue,
            family,
            graphics_family: gpu.queue_family,
            worker: gpu.p2_worker,
            pool: vk::CommandPool::null(),
            commands: Vec::new(),
            semaphores: Vec::new(),
            queries: vk::QueryPool::null(),
            pending: [None; FRAMES_IN_FLIGHT],
            period,
            bits,
            pci: gpu.p2_pci.clone(),
        };
        unsafe {
            me.pool =
                me.d.create_command_pool(
                    &vk::CommandPoolCreateInfo::default()
                        .queue_family_index(family)
                        .flags(vk::CommandPoolCreateFlags::RESET_COMMAND_BUFFER),
                    None,
                )
                .map_err(err("create P4.1 transfer pool"))?;
            me.commands =
                me.d.allocate_command_buffers(
                    &vk::CommandBufferAllocateInfo::default()
                        .command_pool(me.pool)
                        .level(vk::CommandBufferLevel::PRIMARY)
                        .command_buffer_count((FRAMES_IN_FLIGHT * COUNT) as u32),
                )
                .map_err(err("allocate P4.1 transfer commands"))?;
            for _ in 0..FRAMES_IN_FLIGHT * (COUNT + 1) {
                me.semaphores.push(
                    me.d.create_semaphore(&vk::SemaphoreCreateInfo::default(), None)
                        .map_err(err("create P4.1 binary semaphore"))?,
                );
            }
            me.queries =
                me.d.create_query_pool(
                    &vk::QueryPoolCreateInfo::default()
                        .query_type(vk::QueryType::TIMESTAMP)
                        .query_count((FRAMES_IN_FLIGHT * P41_STRIDE) as u32),
                    None,
                )
                .map_err(err("create P4.1 timestamp pool"))?;
        }
        Ok(me)
    }
    fn gate(&self, f: usize, i: usize) -> vk::Semaphore {
        self.semaphores[f * (COUNT + 1) + i]
    }
    fn join(&self, f: usize) -> vk::Semaphore {
        self.gate(f, COUNT)
    }
    fn begin(&self, f: usize, i: usize) -> Result<vk::CommandBuffer> {
        let cb = self.commands[f * COUNT + i];
        unsafe {
            self.d
                .reset_command_buffer(cb, vk::CommandBufferResetFlags::empty())
                .map_err(err("reset P4.1 transfer command"))?;
            self.d
                .begin_command_buffer(
                    cb,
                    &vk::CommandBufferBeginInfo::default()
                        .flags(vk::CommandBufferUsageFlags::ONE_TIME_SUBMIT),
                )
                .map_err(err("begin P4.1 transfer command"))?;
        }
        Ok(cb)
    }
    fn active(&self, f: usize, key: Key) -> Result<bool> {
        let tag = self.pending[f].ok_or("P4.1 missing submit tag")?;
        if tag.key != key || tag.mode != crate::renderer::p41_mode() {
            return Err("P4.1 transfer key or mode changed during draw".into());
        }
        Ok(p41_async(tag.mode, self.worker))
    }
    fn start(&mut self, f: usize, key: Key, cb: vk::CommandBuffer) -> Result<()> {
        key.validate()?;
        let mode = crate::renderer::p41_mode();
        if mode > 2 || f >= FRAMES_IN_FLIGHT || cb == vk::CommandBuffer::null() {
            return Err("invalid P4.1 renderer slot, mode or graphics command".into());
        }
        self.retire(f)?;
        let bands = key.bands();
        self.pending[f] = Some(DmaTag {
            key,
            mode,
            segments: bands.len(),
            bytes: bands.iter().map(|&r| key.bytes(r)).sum(),
            stamps: 0,
        });
        // Reset on graphics. Transfer-only queues may write timestamps but
        // cannot reset the query pool. The first transfer waits for this reset.
        unsafe {
            self.d.cmd_reset_query_pool(
                cb,
                self.queries,
                (f * P41_STRIDE) as u32,
                P41_STRIDE as u32,
            );
        }
        Ok(())
    }
    fn write(&self, cb: vk::CommandBuffer, index: usize) {
        unsafe {
            self.d
                .cmd_write_timestamp2(cb, S::ALL_COMMANDS, self.queries, index as u32);
        }
    }
    fn copy_mark(&self, cb: vk::CommandBuffer, f: usize, i: usize, after: bool) {
        self.write(cb, f * P41_STRIDE + COUNT * 2 + i * 2 + usize::from(after));
    }
    fn retire(&mut self, f: usize) -> Result<()> {
        let Some(tag) = self.pending[f].take() else {
            return Ok(());
        };
        let count = if self.worker { tag.segments } else { 1 };
        if tag.stamps != count * 2 {
            return Err("P4.1 incomplete bounce timing".into());
        }
        let mut ticks = [0u64; P41_STRIDE];
        let (bounce, copy) = ticks.split_at_mut(COUNT * 2);
        let bounce = &mut bounce[..count * 2];
        let copy = &mut copy[..tag.segments * 2];
        unsafe {
            self.d
                .get_query_pool_results(
                    self.queries,
                    (f * P41_STRIDE) as u32,
                    bounce,
                    vk::QueryResultFlags::TYPE_64,
                )
                .map_err(err("read P4.1 bounce timestamps"))?;
            self.d
                .get_query_pool_results(
                    self.queries,
                    (f * P41_STRIDE + COUNT * 2) as u32,
                    copy,
                    vk::QueryResultFlags::TYPE_64,
                )
                .map_err(err("read P4.1 copy timestamps"))?;
        }
        let mask = u64::MAX >> (64 - self.bits);
        for tick in bounce.iter_mut().chain(copy.iter_mut()) {
            *tick &= mask;
        }
        let (bounce_us, copy_us, overlap_us) = p41_time(bounce, copy, self.bits, self.period)?;
        let worker = u8::from(self.worker);
        let family = if p41_async(tag.mode, self.worker) {
            self.family
        } else {
            self.graphics_family
        };
        let csv = |x: &[u64]| x.iter().map(u64::to_string).collect::<Vec<_>>().join(",");
        eprintln!(
            "[p41-dma] trace_frame={} game_frame={} worker={worker} pci={} slot={f} mode={} family={family} segments={} bytes={} bits={} period_ns={} bounce_ticks={} copy_ticks={} bounce_us={bounce_us:.6} copy_us={copy_us:.6} overlap_us={overlap_us:.6}",
            tag.key.trace,
            tag.key.game,
            self.pci,
            tag.mode,
            tag.segments,
            tag.bytes,
            self.bits,
            self.period,
            csv(bounce),
            csv(copy)
        );
        Ok(())
    }
}

// Each device has its own calibrated device domain. Unwrap before converting
// ticks to f64 so large absolute timestamps retain sub-microsecond precision.
fn p41_time(bounce: &[u64], copy: &[u64], bits: u32, ns: f64) -> Result<(f64, f64, f64)> {
    if bounce.is_empty() || copy.is_empty() || !(1..=64).contains(&bits) {
        return Err("P4.1 invalid timing sample".into());
    }
    let delta = |t: u64| ((t.wrapping_sub(bounce[0]) << (64 - bits)) as i64) >> (64 - bits);
    let intervals = |ticks: &[u64]| -> Result<Vec<(i64, i64)>> {
        let v: Vec<_> = ticks
            .chunks_exact(2)
            .map(|p| (delta(p[0]), delta(p[1])))
            .collect();
        if !ticks.len().is_multiple_of(2)
            || v.iter().any(|&(a, b)| b < a)
            || v.windows(2).any(|p| p[1].0 < p[0].1)
        {
            return Err(format!("P4.1 unordered timestamps {ticks:?}"));
        }
        Ok(v)
    };
    let b = intervals(bounce)?;
    let c = intervals(copy)?;
    let scale = ns / 1000.0;
    let total = |v: &[(i64, i64)]| v.iter().map(|&(s, e)| e - s).sum::<i64>() as f64 * scale;
    let mut both = 0;
    for &(s, e) in &b {
        for &(lo, hi) in &c {
            both += (e.min(hi) - s.max(lo)).max(0);
        }
    }
    Ok((total(&b), total(&c), both as f64 * scale))
}

impl End {
    fn p41_submit(
        &mut self,
        queue: vk::Queue,
        cmd: Option<vk::CommandBuffer>,
        index: Option<usize>,
        wait: Option<vk::Semaphore>,
        signal: Option<vk::Semaphore>,
    ) -> Result<()> {
        let fence = if let Some(i) = index {
            if self.pending[i] {
                return Err(format!("P4.1 in-flight fence {i}"));
            }
            let f = self.signals[i];
            unsafe { self.d.reset_fences(&[f]) }.map_err(err("reset P4.1 transfer signal"))?;
            f
        } else {
            vk::Fence::null()
        };
        if let Some(cb) = cmd {
            unsafe { self.d.end_command_buffer(cb) }.map_err(err("end P4.1 command"))?;
        }
        let semaphore = |s| {
            vk::SemaphoreSubmitInfo::default()
                .semaphore(s)
                .stage_mask(S::ALL_COMMANDS)
        };
        let before = wait.map(semaphore);
        let after = signal.map(semaphore);
        let commands = cmd.map(|c| vk::CommandBufferSubmitInfo::default().command_buffer(c));
        let info = vk::SubmitInfo2::default()
            .wait_semaphore_infos(before.as_slice())
            .signal_semaphore_infos(after.as_slice())
            .command_buffer_infos(commands.as_slice());
        unsafe { self.d.queue_submit2(queue, &[info], fence) }.map_err(err("P4.1 submit"))?;
        if let Some(i) = index {
            self.pending[i] = true;
        }
        Ok(())
    }

    fn p41_join(&mut self, f: usize) -> Result<()> {
        // Only wait on a semaphore whose signal operation has been successfully
        // submitted. ALL_COMMANDS orders the continuation and the slot's final
        // renderer fence after all of the local device's DMA work.
        self.p41_submit(self.queue, None, None, Some(self.dma.join(f)), None)
    }
}

fn p41_end<'a>(bridge: &'a mut P3Bridge, gpu: &Gpu) -> Result<&'a mut End> {
    let state = bridge.state.as_mut().ok_or("P4.1 detached bridge")?;
    let end = if gpu.p2_worker {
        &mut state.worker
    } else {
        &mut state.primary
    };
    if !end.matches(gpu) {
        return Err("P4.1 wrong device".into());
    }
    Ok(end)
}

pub(crate) fn p41_primary(
    gpu: &Gpu,
    f: usize,
    key: Key,
    cmd: vk::CommandBuffer,
) -> Result<vk::CommandBuffer> {
    if gpu.p2_worker {
        return Err("P4.1 invalid primary role".into());
    }
    let mut bridge = locked(gpu)?;
    let parent = bridge
        .state
        .as_ref()
        .and_then(|s| s.pending.as_ref())
        .ok_or("P4.1 missing producer before primary")?;
    if parent.key != key || parent.exported != key.bands().len() {
        return Err("P4.1 worker and primary disagree before prefix".into());
    }
    let master = p41_end(&mut bridge, gpu)?;
    master.dma.start(f, key, cmd)?;
    if !master.dma.active(f, key)? {
        return Ok(cmd);
    }
    // This signal covers the old image users, transitions, clears and reference
    // captures. The following graphics dispatch touches only the other rows.
    master.p41_submit(
        master.queue,
        Some(cmd),
        None,
        None,
        Some(master.dma.gate(f, 0)),
    )?;
    master.begin(f, COUNT)
}

pub(crate) fn p41_stamp(
    gpu: &Gpu,
    f: usize,
    key: Key,
    cb: vk::CommandBuffer,
    i: usize,
    begin: bool,
) -> Result<()> {
    let mut bridge = locked(gpu)?;
    let dma = &mut p41_end(&mut bridge, gpu)?.dma;
    if f >= FRAMES_IN_FLIGHT || i >= COUNT || cb == vk::CommandBuffer::null() {
        return Err("P4.1 bad timestamp slot or command".into());
    }
    if dma.worker && i == 0 && begin {
        dma.start(f, key, cb)?;
    }
    let tag = dma.pending[f].as_mut().ok_or("P4.1 stamp before start")?;
    let next = i * 2 + usize::from(!begin);
    if tag.key != key || next != tag.stamps || i >= if dma.worker { tag.segments } else { 1 } {
        return Err("P4.1 invalid bounce timestamp sequence".into());
    }
    tag.stamps += 1;
    dma.write(cb, f * P41_STRIDE + next);
    Ok(())
}

pub(crate) fn p41_drain(gpu: &Gpu) -> Result<()> {
    if gpu.p3_bridge.is_none() {
        return Ok(());
    }
    let mut bridge = locked(gpu)?;
    let dma = &mut p41_end(&mut bridge, gpu)?.dma;
    for f in 0..FRAMES_IN_FLIGHT {
        dma.retire(f)?;
    }
    Ok(())
}

#[cfg(test)]
mod p41_bridge_tests {
    use super::*;
    #[test]
    fn roles() {
        for (m, primary, worker) in [(0, false, false), (1, true, false), (2, true, true)] {
            assert_eq!(p41_async(m, false), primary);
            assert_eq!(p41_async(m, true), worker);
        }
    }
    #[test]
    fn windows_and_clock_rollover() {
        assert_eq!(
            p41_time(&[100, 200], &[50, 110, 120, 190, 195, 220], 64, 1000.).unwrap(),
            (100., 155., 85.)
        );
        assert_eq!(
            p41_time(&[100, 200], &[201, 250], 64, 1000.).unwrap(),
            (100., 49., 0.)
        );
        let n = 1u64 << 36;
        assert_eq!(
            p41_time(&[n - 10, 15], &[n - 6, 9], 36, 1000.).unwrap(),
            (25., 15., 15.)
        );
        assert_eq!(
            p41_time(&[5, 15], &[n - 10, 12], 36, 1000.).unwrap(),
            (10., 22., 7.)
        );
        assert!(p41_time(&[40, 50, 45, 65], &[15, 20], 64, 1000.).is_err());
    }
}
