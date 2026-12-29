// Two extra query positions per renderer slot, after every normal timer
// query. Reset, write and read them only for the isolated replay modes.
fn p66_pair(slot: usize) -> u32 {
    (TIMER_MARKS * FRAMES_IN_FLIGHT + 2 * slot) as u32
}

impl Timer {
    fn p66_probe_retire(&self, gpu: &Gpu, slot: usize, tag: P66Stamp,
                        sky: u64, direct: u64, mask: u64) -> Result<()> {
        let fixed = tag.fixed.ok_or("P6.6 direct probe in live play")?;
        if gpu.p2_worker || tag.audit || !(1..=3).contains(&tag.probe) {
            return Err("P6.6 direct probe in wrong stage".into());
        }
        let mut ticks = [0u64; 2];
        unsafe {
            gpu.device.get_query_pool_results(self.pool, p66_pair(slot), &mut ticks,
                                             vk::QueryResultFlags::TYPE_64)
        }.map_err(vk_err("read retired P6.6 direct probe"))?;
        let [first,last] = ticks.map(|t| t & mask);
        let elapsed = last.wrapping_sub(first) & mask;
        if elapsed == 0 || first.wrapping_sub(sky) & mask >= last.wrapping_sub(sky) & mask
            || last.wrapping_sub(sky) & mask > direct.wrapping_sub(sky) & mask
        {
            return Err("P6.6 probe timestamps outside direct interval".into());
        }
        let probe_us = elapsed as f64 * self.period / 1000.0;
        eprintln!("[p66-probe] trace_frame={} game_frame={} worker=0 pci={} slot={slot} seq={} block={} draw={} mode={} bits={} period_ns={} tick0={first} tick1={last} probe_us={probe_us:.6}",
            tag.trace,tag.game,gpu.p2_pci,fixed.seq,fixed.block,fixed.draw,tag.probe,
            gpu.timestamp_bits,self.period);
        Ok(())
    }
}
