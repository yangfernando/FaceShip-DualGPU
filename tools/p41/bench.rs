fn p41_bench_enabled() -> bool {
    std::env::var("SB4_P41_BENCH").as_deref() == Ok("1")
}

fn p41_modes() -> Result<Vec<u32>> {
    let order = std::env::var("SB4_P41_MODES").unwrap_or_else(|_| "serial,primary,both".into());
    let mut modes = Vec::new();
    for token in order.split(',') {
        let mode = match token {
            "serial" => 0,
            "primary" => 1,
            "both" => 2,
            _ => return Err(format!("invalid P4.1 mode {token:?}")),
        };
        if modes.contains(&mode) { return Err(format!("duplicate P4.1 mode {token}")); }
        modes.push(mode);
    }
    Ok(modes)
}

impl Renderer {
    fn p41_queries(&self) -> Result<()> {
        let worker = self.p2_child.as_ref().ok_or("P4.1 missing worker")?;
        crate::p3_bridge::p41_drain(&worker.gpu)?;
        crate::p3_bridge::p41_drain(&self.gpu)
    }

    fn p41_benchmark(&mut self, frame: &Frame, blended: Option<&dyn Blend>, config: P4Config) -> Result<()> {
        let modes = p41_modes()?;
        let full = std::env::var("SB4_P41_FULL").as_deref() == Ok("1");
        let stages = modes.len() + 1 + usize::from(full);
        let game = config.frame;
        let resources = self.p2_resources;
        // Retire route DMA samples while the original "both" mode is active.
        self.p4_drain()?;
        self.p41_queries()?;
        eprintln!("[p41-begin] game_frame={game} stages={stages}");
        for (index, &mode) in modes.iter().enumerate() {
            self.p41_measure(frame, blended, config, index, mode, 2)?;
        }
        if self.p2_child.is_none() || self.gpu.p3_bridge.is_none() {
            return Err("P4.1 pair missing before single controls".into());
        }
        // Keep both devices alive. Single-device stages cannot submit work to
        // the worker. Always restore the original pair before handling errors.
        let worker = self.p2_child.take();
        let bridge = self.gpu.p3_bridge.take();
        let counts = (self.p2_draws, self.p2_traces);
        let single = self.p41_measure(frame, blended, config, modes.len(), 0, 1)
            .and_then(|()| if full {
                self.p41_measure(frame, blended, config, modes.len()+1, 0, 0)
            } else { Ok(()) });
        self.gpu.p3_bridge = bridge;
        self.p2_child = worker;
        single?;
        if counts != (self.p2_draws, self.p2_traces) || self.p2_resources != resources {
            return Err("P4.1 mirror or resource drift during the single controls".into());
        }
        eprintln!("[p41-complete] game_frame={game} stages={stages}");
        Ok(())
    }

    fn p41_measure(&mut self, frame: &Frame, blended: Option<&dyn Blend>, config: P4Config,
                   index: usize, mode: u32, kind: u32) -> Result<()> {
        let dual = u32::from(kind == 2);
        let split = if kind == 0 { 0 } else {
            std::env::var("SB4_P2_SPLIT").ok().and_then(|s| s.parse::<u32>().ok())
                .filter(|n| (1..=99).contains(n)).ok_or("invalid P4.1 split")?
        };
        let first = self.p4_rows()?;
        let count = config.warmup + 3 * config.draws;
        let expected = (self.p2_draws + u64::from(count), self.p2_traces + u64::from(count));
        p41_override(Some(mode));
        if p41_mode() != mode || (self.gpu.p3_bridge.is_some() && self.p2_child.is_some()) != (dual == 1) {
            return Err("P4.1 wrong mode or active device count".into());
        }
        eprintln!("[p41-stage] index={index} mode={mode} dual={dual} split={split} first_row={first}");
        self.p4_stage(frame, blended, config, kind)?;
        if dual == 1 {
            // P4 has already waited on the graphics fences, including the DMA
            // joins. Read remaining DMA timestamps before changing queue modes.
            self.p41_queries()?;
            let worker = self.p2_child.as_ref().ok_or("P4.1 worker detached mid-stage")?;
            if expected != (self.p2_draws, self.p2_traces) ||
               expected != (worker.p2_draws, worker.p2_traces) || self.p2_resources != worker.p2_resources {
                return Err("P4.1 dual draw count or resource mismatch".into());
            }
        }
        eprintln!("[p41-stage-end] index={index} mode={mode} dual={dual} split={split} first_row={first} draws={count}");
        Ok(())
    }
}
