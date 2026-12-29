// Only the submission thread sees the active cut. Outside a sweep the normal
// P2 percentage (including the pre-freeze route) is used unchanged.
thread_local! {
    static P4_CUT: std::cell::Cell<Option<u32>> = const { std::cell::Cell::new(None) };
}

pub(crate) fn p4_cut() -> Option<u32> {
    P4_CUT.with(|v| v.get())
}

fn p4_parse_splits(raw: &str) -> Result<Vec<u32>> {
    let mut list = Vec::new();
    for token in raw.split(',') {
        let token = token.trim();
        let percent = token.parse::<u32>().ok().filter(|n| (1..=99).contains(n))
            .filter(|_| token.bytes().all(|c| c.is_ascii_digit()))
            .ok_or_else(|| format!("invalid SB4_P4_SPLITS item {token:?}"))?;
        if list.contains(&percent) {
            return Err(format!("duplicate SB4_P4_SPLITS item {percent}"));
        }
        list.push(percent);
    }
    Ok(list)
}

fn p4_splits() -> Result<Option<&'static [u32]>> {
    static VALUE: std::sync::OnceLock<Result<Option<Vec<u32>>>> = std::sync::OnceLock::new();
    VALUE.get_or_init(|| {
        let Some(raw) = std::env::var_os("SB4_P4_SPLITS") else { return Ok(None) };
        p4_parse_splits(raw.to_str().ok_or("invalid SB4_P4_SPLITS text")?).map(Some)
    }).as_ref().map(Option::as_deref).map_err(Clone::clone)
}

impl Renderer {
    fn p4_sweep(&mut self, frame: &Frame, blended: Option<&dyn Blend>, config: P4Config,
                cuts: &[u32]) -> Result<()> {
        let game = config.frame;
        let stages = cuts.len();
        let count = u64::from(config.warmup) + 3 * u64::from(config.draws);
        let resources = self.p2_resources;
        eprintln!("[p4-sweep] game_frame={game} stages={stages}");
        for &split in cuts {
            if p4_cut().is_some() || p4_mode().is_some() || self.gpu.p3_bridge.is_none()
                || !self.p2_child.as_ref().is_some_and(|worker| worker.gpu.p3_bridge.is_some()) {
                return Err("P4 missing live device pair or overlapping sweep stages".into());
            }
            let expected = (self.p2_draws + count, self.p2_traces + count);
            eprintln!("[p4-cut] split={split}");
            P4_CUT.with(|v| v.set(Some(split)));
            // p4_stage runs warmup plus three measured blocks. It retains the
            // Tracer's actual serial and all three P3 communication slots, then
            // drains outstanding GPU work and consumes both endpoints' queries.
            let result = self.p4_stage(frame, blended, config, 2);
            P4_CUT.with(|v| v.set(None));
            result?;
            let worker = self.p2_child.as_ref().ok_or("P4 lost worker during sweep")?;
            if (self.p2_draws, self.p2_traces) != expected
                || (worker.p2_draws, worker.p2_traces) != expected
                || self.p2_resources != resources || worker.p2_resources != resources {
                return Err(format!("P4 draw, trace or resource drift at split {split}"));
            }
        }
        eprintln!("[p4-sweep-complete] game_frame={game} stages={stages}");
        Ok(())
    }
}

#[cfg(test)]
mod p4_sweep_tests {
    use super::*;

    #[test]
    fn preserves_requested_order_and_rejects_bad_percentages() {
        assert_eq!(p4_parse_splits("65, 50,1,99").unwrap(), vec![65, 50, 1, 99]);
        for bad in ["", "0", "100", "-1", "1.5", "50,50", "50,", "50,  ,60", "+50"] {
            assert!(p4_parse_splits(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn cut_is_per_thread() {
        assert_eq!(p4_cut(), None);
        P4_CUT.with(|v| v.set(Some(60)));
        assert_eq!(p4_cut(), Some(60));
        assert_eq!(std::thread::spawn(p4_cut).join().unwrap(), None);
        P4_CUT.with(|v| v.set(None));
        assert_eq!(p4_cut(), None);
    }
}
