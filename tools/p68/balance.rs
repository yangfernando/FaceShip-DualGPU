// All inputs have already passed the P64 retirement, ownership, age and
// consistency checks. Each clock difference stays on its own physical GPU.
#[derive(Clone, Copy, Default)]
struct P68Witness {
    serial: u64,
    ticks: [(u64, u32, f64); 2],
    spans: [f64; 2],
    local: [f64; 2],
    copy: f64,
}

#[derive(Default)]
struct P68Balance {
    previous: Option<P68Witness>,
    witness: P68Witness,
    outside: [f64; 2],
    credit: f64,
    drive: f64,
    dma_bound: bool,
    streak: i32,
    direction: i32,
}

impl P68Balance {
    fn clear_log(&mut self) {
        self.witness = P68Witness::default();
        self.outside = [0.; 2];
        self.credit = 0.;
        self.drive = 0.;
        self.dma_bound = false;
    }

    fn observe(&mut self, serial: u64, sample: &P44Sample, input: P64Decision, flip: bool) {
        let next = P68Witness {
            serial,
            ticks: sample.p68_clock.map(|v| v.unwrap_or_default()),
            spans: sample.timing.map(|v| v.map_or(0., |(local,tail)| local + tail)),
            local: sample.timing.map(|v| v.map_or(0., |(local,_)|local)),
            copy: sample.dma[0].map_or(0., |(_,copy,_)|copy),
        };
        let [p,w] = next.local;
        // Between consecutive bounce starts lies the previous measured
        // bounce+join, plus postprocessing, raster, the next prefix and any
        // idle time. Use only a bounded part of the excess primary interval.
        // Missing/late clocks are never extrapolated across a skipped draw.
        if let Some(old) = self.previous
            && serial == old.serial+1
        {
            let mut outside = [0.; 2];
            let mut valid = true;
            for (i, dst) in outside.iter_mut().enumerate() {
                let (tick,bits,ns) = next.ticks[i];
                let (prior,prior_bits,prior_ns) = old.ticks[i];
                if bits!=prior_bits || ns!=prior_ns || !(1..=64).contains(&bits) {
                    valid = false;
                    break;
                }
                let delta = p64_gap(tick,prior,bits,ns);
                *dst = delta-old.spans[i];
                if !(-50.0..50_000.0).contains(dst) || delta>=50_000. {
                    valid = false;
                }
            }
            if valid {
                self.outside = outside.map(|v|v.max(0.));
                let excess = (self.outside[0]-self.outside[1]).max(0.);
                // Large worker excess means an earlier DMA may just reflect
                // queued work. Keep P64's full reservation in that case.
                let confidence = (1. - input.guard_us/(0.45*p)).clamp(0.,1.);
                self.credit = excess.min(0.18*p).min(0.28*next.copy) * confidence;
            }
        }
        self.witness = next;
        self.previous = Some(next);
        let reserve = (input.guard_us-self.credit).max(0.);
        let gap = input.gap_us;
        let pressure = gap.max(0.) + (gap+reserve).min(0.);
        // If the primary DMA runs continuously from the prefix gate to
        // the final packet, the slower-looking worker has already delivered
        // its rows in time. Its service cost cannot be added to that DMA
        // stream again. Check the same-device residual for gaps between
        // packets, and require a valid pair of outside intervals before
        // removing the queueing guard. A worker-bound draw keeps the guard.
        let slack = p + gap - next.copy;
        self.dma_bound = next.copy >= 0.75*p
            && (-0.005*next.copy..=0.05*next.copy).contains(&slack)
            && next.spans[1] < 1.6*p
            && self.outside[0] > 0.55*p
            && self.outside[1] > 0.20*w;
        let signed = if flip { -1. } else { 1. };
        self.drive = if self.dma_bound {
            // Aim inside the ordinary graphics-join margin. A small late
            // DMA can overlap command processing at the graphics join.
            90. * (gap-next.copy/32.) / (p+w)
        } else {
            50. * pressure / (p+w)
        };
        self.drive = (signed*self.drive).clamp(-4.,4.);
    }

    fn advance(&mut self, filtered: &mut f64, old: u32, base: u32, elapsed: u64, age: u64) -> i32 {
        if age > 6 {
            // P64 permits 12 frames. Such delayed evidence remains logged but
            // cannot steer the fast path or validate its next differential.
            self.streak = 0;
            self.previous = None;
            *filtered = old as f64;
            return 0;
        }
        let (lo,hi) = (base.min(20) as i32, base.max(80) as i32);
        let target = (old as f64+self.drive).clamp(lo as f64,hi as f64);
        *filtered += 0.55*(target-*filtered);
        let sign = if self.drive>=1.15 {1} else if self.drive<=-1.15 {-1} else {0};
        self.streak = if sign != 0 && self.streak.signum()==sign {
            (self.streak+sign).clamp(-4,4)
        } else { sign };
        let reverse = sign*self.direction < 0;
        let distance = (*filtered-old as f64) * sign as f64;
        let settled = if reverse {
            // Avoid bouncing between a prequeued and a just-late packet. A
            // sustained larger change still releases the reversal brake.
            elapsed>=8 && self.streak.abs()>=3 && distance>=if elapsed<32 {3.15} else {1.8}
        } else {
            elapsed>=4 && self.streak.abs()>=2 && distance>=1.1
        };
        if !settled { return 0; }
        let magnitude = if reverse || distance<2.8 {1} else {2};
        let next = (old as i32+sign*magnitude).clamp(lo,hi);
        self.direction = sign;
        self.streak = 0;
        self.previous = None;
        *filtered = next as f64;
        next-old as i32
    }

    fn log(&self, plan: &P44Plan, decision: P64Decision, filtered: f64) {
        let v = self.witness;
        let [(pt,pb,pn),(wt,wb,wn)] = v.ticks;
        crate::p66_emit!(
            "[p68-balance] trace_frame={} game_frame={} feedback={} percent={} step={} filtered={filtered:.6} flip={} p_tick={pt} p_bits={pb} p_ns={pn} w_tick={wt} w_bits={wb} w_ns={wn} p_us={:.6} w_us={:.6} p_span_us={:.6} w_span_us={:.6} copy_us={:.6} p_outer_us={:.6} w_outer_us={:.6} credit_us={:.6} drive_pp={:.6} streak={} direction={} dma_bound={}",
            plan.frame.trace,plan.frame.game,plan.feedback,plan.percent,decision.step,
            u8::from(plan.frame.shape.flip),v.local[0],v.local[1],v.spans[0],v.spans[1],v.copy,
            self.outside[0],self.outside[1],self.credit,self.drive,self.streak,self.direction,
            self.dma_bound as u8
        );
    }
}

#[cfg(test)]
mod p68_balance_tests {
    use super::*;
    #[test]
    fn acceleration_and_reversal_are_bounded() {
        let mut state = P68Balance { drive:-4., ..Default::default() };
        let mut ema = 60.;
        assert_eq!(state.advance(&mut ema,60,60,3,2),0);
        assert_eq!(state.advance(&mut ema,60,60,4,2),-2);
        state.drive=4.;
        for i in 1..8 { assert_eq!(state.advance(&mut ema,58,60,i,2),0); }
        assert_eq!(state.advance(&mut ema,58,60,8,2),1);
        assert_eq!(state.advance(&mut ema,59,60,20,7),0);
        assert_eq!((ema,state.streak),(59.,0));
    }

    #[test]
    fn differential_uses_two_local_clocks_or_neither() {
        let mut calc = P68Balance::default();
        let mut s = P44Sample::default();
        s.timing = [Some((4400.,200.)),Some((4200.,800.))];
        s.dma[0] = Some((4400.,3700.,3600.));
        let d = P64Decision {gap_us:-600.,guard_us:600.,..Default::default()};
        s.p68_clock = [Some((1000,64,1000.)),Some((60000,64,1000.))];
        calc.observe(10,&s,d,false);
        assert_eq!(calc.credit,0.);
        s.p68_clock = [Some((11000,64,1000.)),Some((70000,64,1000.))];
        calc.observe(11,&s,d,true);
        assert_eq!(calc.outside,[5400.,5000.]);
        assert!(calc.drive>0. && calc.credit<400.);
        calc.clear_log();
        calc.observe(13,&s,d,false);
        assert_eq!(calc.credit,0.);
    }

    #[test]
    fn saturated_transfer_targets_the_graphics_join_in_both_directions() {
        let estimate = |p:f64, gap:f64, copy:f64, flip:bool| {
            let mut calc = P68Balance::default();
            let mut s = P44Sample::default();
            s.timing = [Some((p,gap.max(180.))),Some((4200.,800.))];
            s.dma[0] = Some((p,copy,p.min(copy)));
            let d = P64Decision {gap_us:gap,guard_us:(5000.-p).max(0.),..Default::default()};
            for i in [1,2] {
                s.p68_clock = [Some((i*9200,64,1000.)),Some((i*9200+50000,64,1000.))];
                calc.observe(i,&s,d,flip);
            }
            (calc.dma_bound,calc.drive)
        };
        for flip in [false,true] {
            let side = if flip { -1. } else { 1. };
            let (bound,early) = estimate(4100.,-220.,3820.,flip);
            assert!(bound && early*side < -1.15);
            let (bound,balanced) = estimate(3950.,120.,4000.,flip);
            assert!(bound && balanced.abs()<1.);
            let (bound,late) = estimate(3700.,420.,4050.,flip);
            assert!(bound && late*side>1.15);
            assert!(!estimate(3950.,850.,4000.,flip).0);
            assert!(!estimate(6100.,-2900.,3120.,flip).0);
        }
    }
}
