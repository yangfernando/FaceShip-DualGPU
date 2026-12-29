// P4.4. This controller uses only samples retired by the existing renderer
// slot fences. It neither polls Vulkan nor takes ownership of a transport slot.
pub(crate) fn p44_enabled() -> bool {
    static VALUE: OnceLock<bool> = OnceLock::new();
    *VALUE.get_or_init(|| std::env::var("SB4_ADAPTIVE").as_deref() == Ok("1"))
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct P44Shape {
    width: u32,
    rows: u32,
    rate: u32,
    paths: u32,
    bounces: u32,
    base: u32,
    flip: bool,
    mode: u32,
    stage: Option<u32>,
    block: Option<u32>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct P44Frame {
    trace: u64,
    game: u64,
    resources: u64,
    shape: P44Shape,
    cut: bool,
    audit: bool,
}

#[derive(Clone, Copy, Debug)]
struct P44Plan {
    frame: P44Frame,
    percent: u32,
    split: u32,
    reset: bool,
    feedback: u64,
    primary_us: f64,
    worker_us: f64,
    tail_us: f64,
}

#[derive(Clone, Copy, Default)]
struct P44Sample {
    // Both endpoints must have both types of results, tagged by trace serial.
    timing: [Option<(f64, f64)>; 2],
    dma: [Option<(f64, f64, f64)>; 2],
}

impl P44Sample {
    fn durations(&self) -> Option<(f64, f64, f64)> {
        let (p_local, p_tail) = self.timing[0]?;
        let (w_local, w_tail) = self.timing[1]?;
        let (p_bounce, p_copy, p_overlap) = self.dma[0]?;
        let (w_bounce, w_copy, w_overlap) = self.dma[1]?;
        let primary = p_local.max(p_bounce);
        // Local worker timestamps include earlier exported bands, so never add
        // all copies to the already measured worker span. The host clock and
        // timestamps from different adapters are never directly subtracted.
        let import = (p_copy - p_overlap).max(0.0);
        let export = (w_copy - w_overlap).max(0.0);
        let mut worker = (w_local + w_tail).max(w_bounce + export) + import;
        // A primary join longer than unhidden DMA can indicate a late producer.
        // Use the observed total as a lower bound, not a second copy charge.
        let tail = (p_tail - import).max(0.0);
        if tail > (0.05 * primary).max(50.0) {
            worker = worker.max(primary + p_tail);
        }
        if [worker, primary, tail]
            .iter()
            .all(|v| v.is_finite() && *v >= 0.0 && *v < 10_000_000.0)
            && primary > 0.0
            && worker > 0.0
        {
            Some((primary, worker, tail))
        } else {
            None
        }
    }
}

#[derive(Default)]
struct P44Controller {
    pending: std::collections::BTreeMap<u64, (P44Plan, P44Sample)>,
    cached: Option<P44Plan>,
    waiting_for_primary: bool,
    epoch: u64,
    last_change: u64,
    filtered: f64,
}

const P44_MAX_AGE: u64 = 12;

impl P44Controller {
    fn plan(&mut self, worker: bool, frame: P44Frame) -> Result<P44Plan> {
        if !worker {
            let cached = self.cached.ok_or("P4.4 missing worker plan")?;
            if !self.waiting_for_primary || cached.frame != frame {
                return Err(format!(
                    "P4.4 worker and primary frame mismatch {:?} vs {frame:?}",
                    cached.frame
                ));
            }
            self.waiting_for_primary = false;
            return Ok(cached);
        }
        let s = frame.shape;
        if self.waiting_for_primary
            || frame.trace == 0
            || !(1..=99).contains(&s.base)
            || !(1..=2).contains(&s.rate)
            || s.width == 0
            || s.rows <= s.rate
        {
            return Err("P4.4 invalid draw order, rate, size or partition".into());
        }
        let reset = frame.cut
            || self.cached.is_none_or(|old| {
                old.frame.shape != s
                    || frame.trace != old.frame.trace + 1
                    || frame.game < old.frame.game
            });
        if reset {
            self.pending.clear();
            self.filtered = s.base as f64;
            self.last_change = frame.trace;
            self.epoch += 1;
        }
        let height = s.rows.div_ceil(s.rate);
        let mut percent = if reset {
            s.base
        } else {
            self.cached.unwrap().percent
        };
        self.pending
            .retain(|&t, _| frame.trace.saturating_sub(t) <= P44_MAX_AGE);
        let mut feedback = 0;
        let (mut primary_us, mut worker_us, mut tail_us) = (0.0, 0.0, 0.0);
        let sample = self
            .pending
            .iter()
            .rev()
            .find_map(|(&t, (plan, values))| Some((t, plan.split, values.durations()?)));
        if let Some((t, split, (primary, worker, tail))) = sample {
            feedback = t;
            (primary_us, worker_us, tail_us) = (primary, worker, tail);
            // Equalize the two measured costs per row, then smooth the proposed
            // upper boundary. Each estimate uses its own historical split.
            let upper = f64::from(split);
            let lower = f64::from(height - split);
            let (mp, wp) = if s.flip {
                (lower, upper)
            } else {
                (upper, lower)
            };
            let primary_share = 100.0 * worker * mp / (worker * mp + primary * wp);
            let target = if s.flip {
                100.0 - primary_share
            } else {
                primary_share
            };
            let lo = f64::from(s.base.min(20));
            let hi = f64::from(s.base.max(80));
            self.filtered += 0.18 * (target.clamp(lo, hi) - self.filtered);
            let diff = self.filtered - f64::from(percent);
            if frame.trace - self.last_change >= 4 && diff.abs() >= 1.5 {
                percent = (f64::from(percent) + diff.round().clamp(-2.0, 2.0)).clamp(lo, hi) as u32;
                self.last_change = frame.trace;
            }
            // Never count a previously used result twice or regress to one
            // that happened to be retired later from an older slot.
            self.pending.retain(|&serial, _| serial > t);
        }
        let split = (height * percent / 100).clamp(1, height - 1);
        let plan = P44Plan {
            frame,
            percent,
            split,
            reset,
            feedback,
            primary_us,
            worker_us,
            tail_us,
        };
        if !frame.audit {
            self.pending
                .insert(frame.trace, (plan, P44Sample::default()));
        }
        self.cached = Some(plan);
        self.waiting_for_primary = true;
        Ok(plan)
    }
}

// Renderer::p3_worker_first and the following main draw run on the same thread.
// Old generations are invalidated immediately on a cut or a budget change.
thread_local! {
    static P44_PLANNER: std::cell::RefCell<P44Controller> = std::cell::RefCell::new(P44Controller::default());
}

#[allow(clippy::too_many_arguments)]
pub(crate) fn p44_plan(
    gpu: &Gpu,
    trace: u64,
    game: u64,
    resources: u64,
    width: u32,
    rows: u32,
    rate: u32,
    paths: u32,
    bounces: u32,
    base: u32,
    cut: bool,
    audit: bool,
) -> Result<u32> {
    let shape = P44Shape {
        width,
        rows,
        rate,
        paths,
        bounces,
        base,
        flip: reverse(),
        mode: crate::renderer::p41_mode(),
        stage: crate::renderer::p4_mode(),
        block: crate::renderer::p4_index().map(|(b, _)| b),
    };
    let frame = P44Frame {
        trace,
        game,
        resources,
        shape,
        cut,
        audit,
    };
    P44_PLANNER.with(|state| {
        let mut state=state.borrow_mut();
        let p=state.plan(gpu.p2_worker,frame)?;
        if gpu.p2_worker {
            eprintln!("[p44-plan] trace_frame={trace} game_frame={game} width={} height={} base={base} percent={} split_y={} flip={} mode={} rate={rate} paths={paths} bounces={bounces} epoch={} reset={} feedback={} primary_us={:.6} worker_us={:.6} tail_us={:.6} filtered={:.6}",
                width.div_ceil(rate),rows.div_ceil(rate),p.percent,p.split,u8::from(shape.flip),shape.mode,
                state.epoch,u8::from(p.reset),p.feedback,p.primary_us,p.worker_us,p.tail_us,state.filtered);
        }
        Ok(p.percent)
    })
}

pub(crate) fn p44_timing(worker: bool, trace: u64, game: u64, split: u32, local: f64, tail: f64) {
    P44_PLANNER.with(|state| {
        if let Some((plan, sample)) = state.borrow_mut().pending.get_mut(&trace)
            && plan.frame.game == game
            && plan.split == split
        {
            sample.timing[worker as usize] = Some((local, tail));
        }
    });
}

fn p44_dma(worker: bool, key: Key, mode: u32, bounce: f64, copy: f64, overlap: f64) {
    P44_PLANNER.with(|state| {
        if let Some((plan, sample)) = state.borrow_mut().pending.get_mut(&key.trace) {
            let s = plan.frame.shape;
            if key.game == plan.frame.game
                && key.resources == plan.frame.resources
                && mode == s.mode
                && key.rate == s.rate
                && key.paths == s.paths
                && key.bounces == s.bounces
                && key.width == s.width.div_ceil(s.rate)
                && key.height == s.rows.div_ceil(s.rate)
                && key.split == plan.split
            {
                sample.dma[worker as usize] = Some((bounce, copy, overlap));
            }
        }
    });
}

#[cfg(test)]
mod p44_tests {
    use super::*;
    fn frame(trace: u64, flip: bool) -> P44Frame {
        P44Frame {
            trace,
            game: trace + 20,
            resources: trace + 90,
            cut: false,
            audit: false,
            shape: P44Shape {
                width: 1281,
                rows: 721,
                rate: 2,
                paths: 4,
                bounces: 8,
                base: 58,
                flip,
                mode: 2,
                stage: None,
                block: None,
            },
        }
    }
    fn completed() -> P44Sample {
        P44Sample {
            timing: [Some((1000.0, 300.0)), Some((2950.0, 50.0))],
            dma: [Some((980.0, 490.0, 350.0)), Some((2800.0, 270.0, 170.0))],
        }
    }
    fn pair(c: &mut P44Controller, f: P44Frame) -> P44Plan {
        let w = c.plan(true, f).unwrap();
        let p = c.plan(false, f).unwrap();
        assert_eq!(
            (w.split, w.percent, w.feedback),
            (p.split, p.percent, p.feedback)
        );
        p
    }
    #[test]
    fn paired_only_and_bounded() {
        for flip in [false, true] {
            let mut c = P44Controller::default();
            let mut prior = 58;
            let mut moved = 1;
            for n in 1..=90 {
                let p = pair(&mut c, frame(n, flip));
                assert_eq!(p.split, 361 * p.percent / 100);
                assert!((20..=80).contains(&p.percent));
                if p.percent != prior {
                    assert!(n - moved >= 4 && p.percent.abs_diff(prior) <= 2);
                    assert_eq!(p.percent < prior, flip);
                    moved = n;
                }
                prior = p.percent;
                if n > 2 {
                    assert_eq!(p.feedback, n - 2);
                }
                if n > 1 {
                    c.pending.get_mut(&(n - 1)).unwrap().1 = completed();
                }
            }
            assert_ne!(prior, 58);
        }
    }
    #[test]
    fn rejects_drift_and_resets() {
        let mut c = P44Controller::default();
        let first = frame(1, false);
        assert!(c.plan(false, first).is_err());
        c.plan(true, first).unwrap();
        assert!(c.plan(true, first).is_err());
        assert!(
            c.plan(
                false,
                P44Frame {
                    resources: 55,
                    ..first
                }
            )
            .is_err()
        );
        c.plan(false, first).unwrap();
        c.pending.get_mut(&1).unwrap().1 = completed();
        c.pending.get_mut(&1).unwrap().1.timing[1] = None;
        assert_eq!(pair(&mut c, frame(2, false)).feedback, 0);
        c.pending.get_mut(&1).unwrap().1 = completed();
        assert_eq!(pair(&mut c, frame(3, false)).feedback, 1);
        assert_eq!(pair(&mut c, frame(4, false)).feedback, 0);
        for n in 5..=10 {
            let mut f = frame(n, false);
            match n {
                5 => f.cut = true,
                6 => f.shape.rows = 723,
                7 => f.shape.paths = 2,
                8 => f.shape.mode = 1,
                9 => f.shape.block = Some(0),
                _ => f.shape.block = Some(1),
            }
            c.pending.get_mut(&(n - 1)).unwrap().1 = completed();
            let p = pair(&mut c, f);
            assert!(p.reset && p.feedback == 0 && p.percent == 58);
        }
    }
    #[test]
    fn cost_accounting_and_audit_exclusion() {
        assert_eq!(completed().durations(), Some((1000., 3140., 160.)));
        let mut c = P44Controller::default();
        pair(
            &mut c,
            P44Frame {
                audit: true,
                ..frame(1, false)
            },
        );
        assert!(c.pending.is_empty());
        for n in 2..40 {
            assert_eq!(pair(&mut c, frame(n, false)).feedback, 0);
        }
        assert!(c.pending.len() <= P44_MAX_AGE as usize + 1);
    }
}
