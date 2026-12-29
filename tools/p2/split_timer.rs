// Included in trace.rs. The outer renderer guarantees slot completion before reuse.
fn p2_percentage() -> Result<u32> {
    static VALUE: std::sync::OnceLock<Result<u32>> = std::sync::OnceLock::new();
    VALUE.get_or_init(|| {
        let Some(value) = std::env::var_os("SB4_P2_SPLIT") else { return Ok(0) };
        value.to_str().and_then(|s| s.parse::<u32>().ok()).filter(|&p| p < 100)
            .ok_or_else(|| "SB4_P2_SPLIT must be an integer in 0..=99".to_owned())
    }).clone()
}

fn p2_split_row(height: u32, percent: u32) -> u32 {
    if height < 2 { 0 } else { (height * percent / 100).clamp(1, height - 1) }
}

// cs_scene alone needs Constants::corners. Reuse its word during cs_bounce,
// keeping the original 128-byte ABI. Zero selects an unpartitioned dispatch.
fn p2_bounds(first: u32, end: u32) -> [u8; 4] {
    debug_assert!(first < end && end <= u16::MAX as u32);
    (first | (end << 16)).to_ne_bytes()
}

#[derive(Clone, Copy)]
struct P2Dispatch {
    trace_frame: u64,
    game_frame: u64,
    paths: u32,
    width: u32,
    height: u32,
    split: u32,
    rate: u32,
    phase: u32,
    audit: bool,
}

struct P2SplitTimer {
    pool: vk::QueryPool,
    pending: [Option<P2Dispatch>; FRAMES_IN_FLIGHT],
}

impl Tracer {
    // Called after device-idle from the readback flush. Fast exit skips Drop.
    fn p2_drain_timestamps(&mut self, gpu: &Gpu) {
        if let Some(t) = self.p2_split_timer.as_mut() {
            for slot in 0..FRAMES_IN_FLIGHT {
                t.read_completed(gpu, slot);
            }
        }
    }
}

impl P2SplitTimer {
    fn new(gpu: &Gpu) -> Result<Self> {
        if !(1..=64).contains(&gpu.timestamp_bits) || !(gpu.limits.timestamp_period > 0.0) {
            return Err("P2 requires valid timestamps on the trace queue".into());
        }
        let info = vk::QueryPoolCreateInfo::default().query_type(vk::QueryType::TIMESTAMP)
            .query_count(3 * FRAMES_IN_FLIGHT as u32);
        let pool = unsafe { gpu.device.create_query_pool(&info, None) }
            .map_err(vk_err("create P2 timestamp pool"))?;
        Ok(Self { pool, pending: [None; FRAMES_IN_FLIGHT] })
    }

    fn read_completed(&mut self, gpu: &Gpu, slot: usize) {
        let Some(tag) = self.pending[slot].take() else { return };
        let mut ticks = [0u64; 3];
        let status = unsafe {
            gpu.device.get_query_pool_results(self.pool, slot as u32 * 3, &mut ticks,
                                                vk::QueryResultFlags::TYPE_64)
        };
        if let Err(error) = status {
            eprintln!("[p2-split-error] trace_frame={} slot={slot} pci={} query={error:?}",
                      tag.trace_frame, gpu.p2_pci);
            return;
        }
        let mask = u64::MAX >> (64 - gpu.timestamp_bits);
        let ns = f64::from(gpu.limits.timestamp_period);
        let us = |i: usize| (ticks[i + 1].wrapping_sub(ticks[i]) & mask) as f64 * ns / 1000.0;
        eprintln!("[p2-split] trace_frame={} slot={slot} worker={} pci={} width={} height={} rate={} phase={} split={} audit={} top_us={:.6} bottom_us={:.6} bits={} period_ns={ns} tick0={} tick1={} tick2={} game_frame={} paths={}",
            tag.trace_frame, gpu.p2_worker as u8, gpu.p2_pci, tag.width, tag.height, tag.rate,
            tag.phase, tag.split, tag.audit as u8, us(0), us(1), gpu.timestamp_bits,
            ticks[0], ticks[1], ticks[2], tag.game_frame, tag.paths);
    }

    fn mark(&self, d: &ash::Device, cmd: vk::CommandBuffer, slot: usize, n: u32) {
        unsafe {
            d.cmd_write_timestamp2(cmd, vk::PipelineStageFlags2::ALL_COMMANDS, self.pool, slot as u32 * 3 + n);
        }
    }
}

#[cfg(test)]
mod p2_split_tests {
    use super::*;

    #[test]
    fn bounce_rows_are_covered_exactly_once_even_across_phase_changes() {
        for rows in [1u32, 2, 3, 7, 8, 9, 15, 16, 17, 719, 1081, 2160, 2502, 65535] {
            for rate in [1, 2] {
                let height = rows.div_ceil(rate);
                for percent in [1, 25, 50, 63, 75, 99] {
                    let split = p2_split_row(height, percent);
                    for phase in 0..rate {
                        let mut seen = 0;
                        let mut clear = 0;
                        for (lo, hi) in [(0, split), (split, height)] {
                            if lo == hi { continue; }
                            let word = u32::from_ne_bytes(p2_bounds(lo, hi));
                            for local in 0..(hi - lo).next_multiple_of(8) {
                                let global = (word & 65535) + local;
                                if global >= word >> 16 { continue; }
                                assert_eq!(global, seen);
                                seen += 1;
                                clear += u32::from(global * rate + phase >= rows);
                            }
                        }
                        assert_eq!(seen, height);
                        assert_eq!(clear, u32::from(rows % rate != 0 && phase == 1));
                    }
                }
            }
        }
    }
}
