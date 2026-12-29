// Direct scheduling is slower than the row controller. The two endpoints
// always consume one pair from the same retired P64 feedback serial.
#[derive(Clone, Copy, Default, Debug)]
struct P68BandChoice {
    counts: [u32;2],
    times: Option<[f64;2]>,
    reset: bool,
}

#[derive(Clone, Copy, Default)]
struct P68BandReading {
    trace: u64,
    times: [Option<f64>;2],
}

#[derive(Default)]
struct P68Bands {
    seed: u32,
    counts: [u32;2],
    since: u64,
    consumed: u64,
    ema: [Option<f64>;2],
    streak: [i32;2],
    last_direction: [i32;2],
    // P44 drops inputs older than 12 frames. Avoid a second allocating map
    // and reject any ring entry with an unexpected trace number.
    clock: [P68BandReading;16],
}

impl P68Bands {
    fn observe(&mut self, trace:u64, worker:bool, us:f64) {
        if trace<self.since || trace<=self.consumed { return; }
        let entry = &mut self.clock[trace as usize % 16];
        if entry.trace != trace {
            *entry = P68BandReading { trace, times:[None;2] };
        }
        entry.times[worker as usize] = Some(us);
    }

    fn sample(&self, trace:u64, feedback:u64, audit:bool) -> Option<[f64;2]> {
        if audit || feedback < self.since || feedback <= self.consumed ||
           !(1..=P44_MAX_AGE).contains(&trace.saturating_sub(feedback)) {
            return None;
        }
        let entry = self.clock[feedback as usize % 16];
        let times = [entry.times[0]?,entry.times[1]?];
        (entry.trace == feedback && times.iter().all(|&us| us>0.0 && us<100_000.0)).then_some(times)
    }

    fn advance(&mut self, trace:u64, feedback:u64, audit:bool, reset:bool, seed:u32) -> Result<P68BandChoice> {
        if !matches!(seed,4|8|16|32|64) {
            return Err("P6.8 direct starting count must be 4/8/16/32/64".into());
        }
        let reset = reset || seed != self.seed;
        if reset {
            *self = Self { seed, counts:[seed;2], since:trace, ..Self::default() };
        }
        let times = self.sample(trace,feedback,audit);
        if let Some(pair) = times {
            self.consumed = feedback;
            let before = self.counts;
            for role in 0..2 {
                let smooth = self.ema[role].map_or(pair[role], |old| old+0.25*(pair[role]-old));
                self.ema[role] = Some(smooth);
                let n = before[role];
                // Microseconds per band. Keep the low-load thresholds, but
                // use the measured midrange benefit of 32 primary bands.
                // Enter 32 at >1440 us and return at <1120 us. Enter 64 at
                // >2880 us and return at <2240 us. The worker has its own cost.
                let (up,down,min) = if role == 0 {
                    (if n<=8 {175.} else {90.},if n<=16 {60.} else {35.},4)
                } else { (260.,90.,seed.min(8)) };
                let direction = if smooth > up*f64::from(n) { 1 }
                                else if smooth < down*f64::from(n) { -1 } else { 0 };
                let streak = self.streak[role];
                self.streak[role] = if direction != 0 && streak.signum() == direction {
                    (streak+direction).clamp(-4,4)
                } else { direction };
                let dwell = if direction == -self.last_direction[role] { 24 } else { 12 };
                if self.streak[role].abs()<4 || trace.saturating_sub(self.since)<dwell { continue; }
                let next = if direction>0 { (2*n).min(64) } else { (n/2).max(min) };
                if next != n {
                    self.counts[role] = next;
                    self.last_direction[role] = direction;
                }
            }
            if before != self.counts {
                self.ema = [None;2];
                self.streak = [0;2];
                self.since = trace;
            }
        }
        Ok(P68BandChoice { counts:self.counts, times, reset })
    }
}

// Called only after the renderer slot's existing graphics fence retires.
// The two ticks belong to one physical device. No cross-GPU subtraction.
pub(crate) fn p68_direct_time(gpu:&Gpu, trace:u64, game:u64, slot:usize, ticks:[u64;2]) -> Result<()> {
    let bits = gpu.timestamp_bits;
    let ns = f64::from(gpu.limits.timestamp_period);
    if !(1..=64).contains(&bits) || !(ns>0. && ns.is_finite()) {
        return Err("P6.8 invalid direct timer".into());
    }
    let mask = u64::MAX>>(64-bits);
    let [a,b] = ticks.map(|t| t & mask);
    let us = (b.wrapping_sub(a)&mask) as f64 * ns / 1000.;
    let worker = gpu.p2_worker;
    P44_PLANNER.with(|cell| {
        let mut state = cell.borrow_mut();
        if state.pending.get(&trace).is_some_and(|(p,_)|
            p.frame.game==game && !p.frame.audit && p.p68_bands.counts[0]!=0) {
            state.direct_bands.observe(trace,worker,us);
        }
    });
    crate::p66_emit!("[p68-direct] trace_frame={trace} game_frame={game} worker={} slot={slot} bits={bits} period_ns={ns} tick0={a} tick1={b} direct_us={us:.6}", worker as u8);
    Ok(())
}

pub(crate) fn p68_segments(worker:bool,trace:u64,game:u64) -> Result<u32> {
    if !crate::renderer::p68_bands() { return Ok(crate::renderer::p67_segments()); }
    P44_PLANNER.with(|cell| {
        let state = cell.borrow();
        let p = state.cached.ok_or("P6.8 missing band plan")?;
        let count = p.p68_bands.counts[worker as usize];
        if p.frame.trace != trace || p.frame.game != game || state.waiting_for_primary != worker ||
            !matches!(count,4|8|16|32|64) {
            return Err("P6.8 unpaired direct plan".into());
        }
        Ok(count)
    })
}

#[cfg(test)]
mod p68_band_tests {
    use super::*;

    fn pair(c:&mut P68Bands,n:u64,p:f64,w:f64)->P68BandChoice {
        let f=n.saturating_sub(3);
        c.observe(f,true,w);
        c.observe(f,false,p);
        c.advance(n,f,false,n==1,16).unwrap()
    }

    #[test]
    fn paired_only_and_no_stale_or_audit_feedback() {
        let mut c = P68Bands::default();
        assert!(c.advance(1,0,false,false,16).unwrap().reset);
        c.observe(1,false,4200.);
        assert!(c.advance(2,1,false,false,16).unwrap().times.is_none());
        c.observe(1,true,900.);
        assert!(c.advance(3,1,true,false,16).unwrap().times.is_none());
        assert_eq!(c.advance(4,1,false,false,16).unwrap().times,Some([4200.,900.]));
        assert!(c.advance(5,1,false,false,16).unwrap().times.is_none());
        c.observe(4,true,900.);
        c.observe(4,false,4200.);
        assert!(c.advance(17,4,false,false,16).unwrap().times.is_none());
        c.observe(16,true,900.);
        c.observe(16,false,f64::NAN);
        assert!(c.advance(18,16,false,false,16).unwrap().times.is_none());
        assert!(c.advance(19,16,false,true,16).unwrap().reset);
        assert!(c.advance(20,16,false,false,32).unwrap().reset);
        assert!(c.advance(21,0,false,true,2).is_err());
    }

    #[test]
    fn dwell_independent_choices_and_reverse_guard() {
        let mut c = P68Bands::default();
        for n in 1..13 { assert_eq!(pair(&mut c,n,4800.,700.).counts,[16,16]); }
        assert_eq!(pair(&mut c,13,4800.,700.).counts,[32,8]);
        for n in 14..16 { assert!(pair(&mut c,n,500.,4900.).times.is_none()); }
        for n in 16..37 { assert_eq!(pair(&mut c,n,500.,4900.).counts,[32,8]); }
        assert_eq!(pair(&mut c,37,500.,4900.).counts,[16,16]);
        let reset = c.advance(38,35,false,true,16).unwrap();
        assert!(reset.reset && reset.times.is_none());
        assert_eq!(reset.counts,[16,16]);
    }

    #[test]
    fn bounded_without_threshold_chatter() {
        let mut c = P68Bands::default();
        for n in 1..=80 {
            let v=if n%2==0 {1500.} else {1200.};
            assert_eq!(pair(&mut c,n,v,2400.).counts,[16,16]);
        }
        for n in 81..=180 { pair(&mut c,n,20000.,20000.); }
        assert_eq!(c.counts,[64,64]);
        for n in 181..=300 { pair(&mut c,n,100.,100.); }
        assert_eq!(c.counts,[4,8]);
    }

    #[test]
    fn primary_cost_tiers_and_hysteresis() {
        let mut c = P68Bands::default();
        for n in 1..=13 { pair(&mut c,n,1600.,1200.); }
        assert_eq!(c.counts,[32,8]);
        // Faster after the split, but still busy enough to hold 32.
        for n in 14..=70 { assert_eq!(pair(&mut c,n,1475.,1200.).counts,[32,8]); }
        for n in 71..=110 { pair(&mut c,n,3500.,1200.); }
        assert_eq!(c.counts,[64,8]);
        for n in 111..=150 { assert_eq!(pair(&mut c,n,2450.,1200.).counts,[64,8]); }
        for n in 151..=200 { pair(&mut c,n,1250.,1200.); }
        assert_eq!(c.counts,[32,8]);
        for n in 201..=260 { pair(&mut c,n,850.,1200.); }
        assert_eq!(c.counts,[8,8]);
        for n in 261..=300 { pair(&mut c,n,1350.,1200.); }
        assert_eq!(c.counts,[8,8]);
    }
}
