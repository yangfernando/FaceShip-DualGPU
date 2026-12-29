// Only subtract timestamps produced on the primary GPU, in its calibrated
// timestamp domain. Convert to floating point after unwrapping the counter.
fn p64_gap(last_dma: u64, bounce_end: u64, bits: u32, period_ns: f64) -> f64 {
    let shift = 64 - bits;
    let signed = ((last_dma.wrapping_sub(bounce_end) << shift) as i64) >> shift;
    signed as f64 * period_ns / 1000.0
}

// Called only after both queue sets and all delayed timestamps have drained.
// Retain the diagnostic epoch counter, but no costs, slots or policy state.
pub(crate) fn p64_reset() {
    P44_PLANNER.with(|planner| {
        let epoch = planner.borrow().epoch;
        *planner.borrow_mut() = P44Controller { epoch, ..Default::default() };
    });
}

#[derive(Clone, Copy, Default)]
struct P64Decision {
    source_percent: u32,
    gap_us: f64,
    guard_us: f64,
    error_pp: f64,
    step: i32,
}

impl P44Sample {
    fn p64_input(&self, source_percent: u32, flip: bool) -> Option<P64Decision> {
        let (p, tail) = self.timing[0]?;
        let (w, export_tail) = self.timing[1]?;
        let gap_us = self.primary_gap?;
        let sane = |x: f64| (0.0..100_000.0).contains(&x);
        if ![p, tail, w, export_tail, gap_us.abs()].into_iter().all(sane)
            || p == 0.0 || w == 0.0
        {
            return None;
        }
        for &(bounce, copy, overlap) in self.dma.iter().flatten() {
            if ![bounce, copy, overlap].into_iter().all(sane)
                || copy == 0.0 || overlap > bounce.min(copy) + 0.01
            {
                return None;
            }
        }
        // The last DMA is ordered after the primary prefix and before the
        // graphics join. Discard inconsistent counters or unbounded stalls.
        if gap_us < -p - 50.0 || gap_us > tail + 50.0 {
            return None;
        }
        // The worker is launched first. While the main graphics queue is
        // backlogged, previous frames can make an already busy worker look
        // artificially early. Reserve its excess measured service time before
        // moving more rows to it. A late packet is an actual wait, regardless
        // of which queue prepared it.
        let guard_us = (w + export_tail - p).max(0.0);
        let drive = gap_us.max(0.0) + (gap_us + guard_us).min(0.0);
        let direction = if flip { -1.0 } else { 1.0 };
        let error_pp = (direction * 50.0 * drive / (p + w)).clamp(-4.0, 4.0);
        Some(P64Decision {
            source_percent, gap_us, guard_us, error_pp, step: 0,
        })
    }
}

#[derive(Default)]
struct P64Filter {
    streak: i32,
    last_direction: i32,
}

impl P64Filter {
    fn advance(&mut self, filtered: &mut f64, input: P64Decision, base: u32, elapsed: u64) -> i32 {
        let lo = base.min(20) as i32;
        let hi = base.max(80) as i32;
        let old = input.source_percent as i32;
        let target = (old as f64 + input.error_pp).clamp(lo as f64, hi as f64);
        *filtered += 0.4 * (target - *filtered);
        let direction = if input.error_pp.abs() < 1.5 {
            0
        } else if input.error_pp > 0.0 { 1 } else { -1 };
        self.streak = if direction != 0 && self.streak.signum() == direction {
            (self.streak + direction).clamp(-3, 3)
        } else {
            direction
        };
        let reversing = self.last_direction != 0 && direction == -self.last_direction;
        let dwell = if reversing { 12 } else { 4 };
        if self.streak.abs() < 3 || elapsed < dwell
            || (*filtered - old as f64) * (direction as f64) < 1.5
        {
            return 0;
        }
        let step = direction * if reversing { 1 } else { 2 };
        let next = (old + step).clamp(lo, hi);
        self.last_direction = direction;
        self.streak = 0;
        *filtered = next as f64;
        next - old
    }
}

#[cfg(test)]
mod p64_tests {
    use super::*;

    fn sample(gap: f64) -> P44Sample {
        P44Sample {
            primary_gap: Some(gap),
            timing: [Some((6000., 1000.)), Some((8000., 600.))],
            dma: [Some((5900., 3000., 2500.)), Some((7500., 3000., 2200.))],
        }
    }

    #[test]
    fn signed_gap_wraps_and_busy_worker_keeps_margin() {
        assert_eq!(p64_gap(4, 250, 8, 1000.), 10.);
        assert_eq!(p64_gap(250, 4, 8, 1000.), -10.);
        let input = |gap, flip| sample(gap).p64_input(56, flip).unwrap();
        assert_eq!(input(-2600., false).error_pp, 0.);
        assert_eq!(input(-4300., false).error_pp, -4.);
        assert_eq!(input(-4300., true).error_pp, 4.);
        assert!(input(700., false).error_pp > 0.);
        for invalid in [f64::NAN, -8000., 1500., f64::INFINITY] {
            assert!(sample(invalid).p64_input(56, false).is_none());
        }
    }

    #[test]
    fn step_then_brake_on_reversal() {
        let mut filter = P64Filter::default();
        let mut ema = 60.;
        let earlier = sample(-4400.).p64_input(60, false).unwrap();
        for n in 1..=4 {
            let step = filter.advance(&mut ema, earlier, 60, n);
            assert_eq!(step, if n == 4 { -2 } else { 0 });
        }
        assert_eq!(ema, 58.);
        let later = sample(960.).p64_input(58, false).unwrap();
        for n in 1..=12 {
            let step = filter.advance(&mut ema, later, 60, n);
            assert_eq!(step, if n == 12 { 1 } else { 0 });
        }
        assert_eq!(ema, 59.);
    }

    fn frame(trace: u64) -> P44Frame {
        P44Frame {
            trace, game: trace, resources: 5, cut: false, audit: false,
            shape: P44Shape {
                p64: true, width: 1280, rows: 720, rate: 1, paths: 2, bounces: 4,
                base: 57, flip: false, mode: 2, stage: None, block: None,
            },
        }
    }
    fn pair(c: &mut P44Controller, frame: P44Frame) -> P44Plan {
        let w = c.plan(true, frame).unwrap();
        let p = c.plan(false, frame).unwrap();
        assert_eq!((w.feedback, w.split), (p.feedback, p.split));
        p
    }

    #[test]
    fn no_reuse_across_audit_cut_expiry_or_stage() {
        P44_PLANNER.with(|planner| {
            let mut c = planner.borrow_mut();
            pair(&mut c, frame(1));
            c.pending.get_mut(&1).unwrap().1 = sample(-3900.);
            assert_eq!(pair(&mut c, P44Frame { audit:true, ..frame(2) }).feedback, 0);
            assert_eq!(pair(&mut c, frame(3)).feedback, 1);
            assert!(!c.pending.contains_key(&2));
            c.pending.get_mut(&3).unwrap().1 = sample(-3900.);
            let p = pair(&mut c, P44Frame { cut:true, ..frame(4) });
            assert!(p.reset && p.feedback == 0);
            for n in 5..=16 {
                assert_eq!(pair(&mut c, frame(n)).feedback, 0);
            }
            c.pending.get_mut(&4).unwrap().1 = sample(-3900.);
            assert_eq!(pair(&mut c, frame(17)).feedback, 0);
        });
        p64_reset();
        P44_PLANNER.with(|planner| {
            let mut c = planner.borrow_mut();
            assert!(c.pending.is_empty() && c.cached.is_none());
            assert!(pair(&mut c, frame(18)).reset);
        });
        p64_reset();
    }
}
