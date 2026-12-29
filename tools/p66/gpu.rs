// Per-slot ownership follows the outer renderer fence. The first 8 marks
// are written in the prefix. Mark 8 (and the denoiser) use the continuation.
// A local worker has no denoiser and never writes marks 9..14.
#[derive(Clone, Copy)]
struct P66Stamp {
    trace: u64,
    game: u64,
    fixed: Option<P4Tag>,
    shape: [u32; 5],
    layer: bool,
    denoise: bool,
    audit: bool,
    expected: usize,
    next: usize,
}

impl Tracer {
    // At a stage boundary the caller has already drained both devices.
    pub(crate) fn p66_drain(&mut self, gpu: &Gpu) -> Result<()> {
        if let Some(t) = self.timer.as_mut() {
            for f in 0..FRAMES_IN_FLIGHT { t.p66_retire(gpu, f)?; }
        }
        Ok(())
    }
}

impl Timer {
    fn p66_retire(&mut self, gpu: &Gpu, slot: usize) -> Result<()> {
        let Some(tag) = self.p66[slot].take() else { return Ok(()) };
        let bits = gpu.timestamp_bits;
        if !(1..=64).contains(&bits) || !(self.period > 0.0 && self.period.is_finite())
            || tag.next != tag.expected || (tag.expected == 9) != gpu.p2_worker
        {
            return Err(format!("invalid P6.6 timer slot={slot} trace={} marks={}", tag.trace, tag.next));
        }
        let mut data = [0u64; TIMER_MARKS];
        let marks = tag.expected;
        // Never set WAIT. All submissions for this renderer slot have already
        // retired, including the DMA joins. An unavailable query is a fault.
        unsafe {
            gpu.device.get_query_pool_results(self.pool, (slot*TIMER_MARKS) as u32,
                                              &mut data[..marks], vk::QueryResultFlags::TYPE_64)
        }.map_err(vk_err("read retired P6.6 GPU timer"))?;
        self.written[slot] = false;
        let mask = u64::MAX >> (64 - bits);
        for value in &mut data[..marks] { *value &= mask; }
        if self.legacy && marks == TIMER_MARKS {
            self.taken.push((self.way[slot], std::array::from_fn(|i|
                (data[i+1].wrapping_sub(data[i]) & mask) as f64 * self.period / 1e3)));
        }
        let (seq,block,draw) = tag.fixed.map_or((0,0,0),|p| (p.seq,p.block,p.draw));
        let [width,rows,rate,paths,bounces] = tag.shape;
        let mut ticks = String::with_capacity(marks*21);
        use std::fmt::Write as _;
        for (i,tick) in data[..marks].iter().enumerate() {
            if i != 0 { ticks.push(','); }
            write!(&mut ticks, "{tick}").unwrap();
        }
        eprintln!("[p66-gpu] trace_frame={} game_frame={} worker={} pci={} slot={slot} seq={seq} block={block} draw={draw} bits={bits} period_ns={} marks={marks} ticks={ticks} width={width} rows={rows} rate={rate} paths={paths} bounces={bounces} layer={} denoise={} audit={}",
            tag.trace,tag.game,gpu.p2_worker as u8,gpu.p2_pci,self.period,
            tag.layer as u8,tag.denoise as u8,tag.audit as u8);
        Ok(())
    }
}
