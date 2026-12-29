// Synchronous replay on the owning render thread. A borrowed Frame and its Blend
// stay alive through the sweeps. No callback advances input, game logic or pacing.
thread_local! {
    static P4_DRAW: std::cell::Cell<Option<(u32,u32)>> = const { std::cell::Cell::new(None) };
    // Suite only: 2 dual, 1 local split, 0 local full. No active override
    // while drawing the route, in standalone runs, or during shutdown.
    static P4_MODE: std::cell::Cell<Option<u32>> = const { std::cell::Cell::new(None) };
    static P4_EXIT: std::cell::Cell<Option<i32>> = const { std::cell::Cell::new(None) };
}

pub(crate) fn p4_index() -> Option<(u32,u32)> { P4_DRAW.with(|v| v.get()) }
pub(crate) fn p4_mode() -> Option<u32> { P4_MODE.with(|v| v.get()) }
pub(crate) fn p4_done() -> bool { P4_EXIT.with(|v| v.get().is_some()) }
pub(crate) fn p4_take_exit() -> Option<i32> { P4_EXIT.with(|v| v.take()) }

#[derive(Clone, Copy)]
struct P4Config {
    frame: u64,
    warmup: u32,
    draws: u32,
    suite: bool,
}

impl Renderer {
    fn p4_prepare(&mut self) -> Result<()> {
        if std::env::var_os("SB4_P4_FRAME").is_none() {
            return Ok(());
        }
        let number = |name: &str, max: u32| -> Result<u32> {
            std::env::var(name).ok().and_then(|s| s.parse().ok()).filter(|n| (1..=max).contains(n))
                .ok_or_else(|| format!("invalid {name}"))
        };
        let config = P4Config {
            frame: number("SB4_P4_FRAME", 10_000_000)? as u64,
            warmup: number("SB4_P4_WARMUP", 100_000)?,
            draws: number("SB4_P4_DRAWS", 100_000)?,
            suite: std::env::var("SB4_P4_SUITE").as_deref() == Ok("1"),
        };
        if config.suite && (self.p2_child.is_none() || self.gpu.p3_bridge.is_none()) {
            return Err("P4 suite requires an initialized P3 pair".into());
        }
        if self.log.is_none() || self.settings.interpolate || self.framegen.is_some() || self.upscale.is_some()
            || self.settings.hdr || self.settings.dump.is_some() || !self.tracing_wanted() || self.vr_screen {
            return Err("P4 needs a logged, non-interpolated SDR path-traced window without upscaling".into());
        }
        // P3 compiles both tracers up front. Do the same for single-card runs so
        // even a cold driver cache cannot postpone the first trace past the target.
        if self.tracer.is_none() {
            let cache = self.tracer_cache();
            self.tracer = Some(trace::Tracer::new(&self.gpu, cache)?);
        }
        let start = Instant::now();
        let tracer = self.tracer.as_mut().ok_or("P4 missing tracer")?;
        while !tracer.ready()? {
            if start.elapsed() > Duration::from_secs(120) {
                return Err("P4 timeout compiling the tracer".into());
            }
            std::thread::sleep(Duration::from_millis(1));
        }
        self.p4_config = Some(config);
        Ok(())
    }

    fn p4_output(&mut self, f: usize) -> Result<Shown> {
        let sc = self.swapchain.as_ref().ok_or("P4 missing output format")?;
        let (extent, format) = (sc.extent, sc.format);
        if self.p4_targets[f].is_none() {
            let usage = vk::ImageUsageFlags::TRANSFER_DST | vk::ImageUsageFlags::COLOR_ATTACHMENT;
            self.p4_targets[f] = Some(self.gpu.create_image(&mut self.alloc, format, extent, 1, usage, vk::ImageAspectFlags::COLOR)?);
        }
        let out = self.p4_targets[f].as_ref().ok_or("P4 output allocation failed")?;
        if out.extent != extent || out.format != format || sc.signal != Signal::Sdr {
            return Err("P4 output format changed".into());
        }
        Ok(Shown { image: out.image, view: out.view, extent, format, mode: sc.mode,
                   signal: sc.signal, readable: false, handed_over: vk::ImageLayout::GENERAL })
    }

    fn p4_drain(&self) -> Result<()> {
        // Only fences attached to real queue submissions are eligible. The last
        // submission for each renderer slot follows its P3 bridge continuation.
        for r in std::iter::once(self).chain(self.p2_child.as_deref()) {
            let fences: Vec<_> = r.frames.iter().filter(|s| s.submitted).map(|s| s.fence).collect();
            if fences.is_empty() {
                return Err("P4 no submitted renderer slots".into());
            }
            unsafe { r.gpu.device.wait_for_fences(&fences, true, 10_000_000_000) }
                .map_err(vk_err("P4 wait for submitted slots"))?;
        }
        Ok(())
    }

    fn p4_rows(&self) -> Result<usize> {
        self.log.as_ref().map(FrameLog::p4_count).ok_or_else(|| "P4 missing frame log".to_owned())
    }

    fn p4_fixed(&mut self, frame: &Frame, blended: Option<&dyn Blend>, config: P4Config) -> Result<()> {
        if !self.p4_displayed || !self.p2_recorded || self.prepared != frame.number || self.traced_views.is_none() {
            return Err(format!("P4 frame {} was not a complete presented trace", frame.number));
        }
        if !config.suite {
            return self.p4_repeat(frame, blended, config);
        }
        let game = config.frame;
        eprintln!("[p4-suite] game_frame={game} stages=3");
        self.p4_stage(frame, blended, config, 2)?;
        // The dual pass has drained all real submissions and retired both sets
        // of queries. Park BOTH references without destroying either endpoint.
        // No secondary draw, worker submission or bridge action is possible
        // through p4_draw_once until these fields are restored.
        if self.p2_child.is_none() || self.gpu.p3_bridge.is_none() {
            return Err("P4 pair detached before single-device controls".into());
        }
        let worker = self.p2_child.take();
        let bridge = self.gpu.p3_bridge.take();
        let counters = (self.p2_draws, self.p2_traces);
        let single = self.p4_stage(frame, blended, config, 1)
            .and_then(|()| self.p4_stage(frame, blended, config, 0));
        // No early return between take() and restore, including on WM_CLOSE,
        // a driver error, failed audit, or a timed-out single-device fence.
        self.gpu.p3_bridge = bridge;
        self.p2_child = worker;
        single?;
        if counters != (self.p2_draws, self.p2_traces) {
            return Err("P4 mirror counters changed during single-device controls".into());
        }
        eprintln!("[p4-suite-complete] game_frame={game} stages=3");
        Ok(())
    }

    fn p4_stage(&mut self, frame: &Frame, blended: Option<&dyn Blend>,
                config: P4Config, mode: u32) -> Result<()> {
        let first = self.p4_rows()?;
        let game = config.frame;
        let draws = config.warmup + 3 * config.draws;
        eprintln!("[p4-stage] mode={mode} game_frame={game} first_row={first}");
        P4_MODE.with(|v| v.set(Some(mode)));
        let stage = self.p4_repeat(frame, blended, config);
        P4_DRAW.with(|v| v.set(None));
        P4_MODE.with(|v| v.set(None));
        stage?;
        if self.p4_rows()? != first + draws as usize {
            return Err("P4 stage row count mismatch".into());
        }
        eprintln!("[p4-stage-end] mode={mode} game_frame={game} first_row={first} draws={draws}");
        Ok(())
    }

    fn p4_finish_queries(&mut self) -> Result<()> {
        for f in 0..FRAMES_IN_FLIGHT {
            self.read_gpu_time(f);
        }
        self.tracer.as_mut().ok_or("P4 missing tracer during drain")?.p4_stage_end(&self.gpu)
    }

    fn p4_repeat(&mut self, frame: &Frame, blended: Option<&dyn Blend>, config: P4Config) -> Result<()> {
        // A static view's previous matrices are its own. Preserve the identical
        // geometry and blended blocks, not the motion of the transition into it.
        let motion: Vec<Blocks> = frame.commands.iter().enumerate().map(|(i, command)| {
            if let Command::Draw(d) = command {
                blended.and_then(|b| b.blocks().get(i)).copied().unwrap_or(d.blocks)
            } else {
                Blocks::default()
            }
        }).collect();
        let (game, warmup, draws) = (config.frame, config.warmup, config.draws);
        let sc = self.swapchain.as_ref().ok_or("P4 no presentation chain at freeze")?;
        let resources = self.p2_resources;
        let devices = 1 + usize::from(self.p2_child.is_some());
        eprintln!("[p4-begin] game_frame={game} warmup={warmup} blocks=3 draws={draws} first_row={} offscreen=1 swapchain_present=0 output_width={} output_height={} resources={resources} devices={devices}",
                  self.p4_rows()?, sc.extent.width, sc.extent.height);
        for block in 0..=3 {
            let count = if block == 0 { warmup } else { draws };
            let first = self.p4_rows()?;
            self.p4_drain()?;
            P4_DRAW.with(|v| v.set(Some((block,0))));
            if crate::window::p4_poll() {
                return Err("P4 closing the window".into());
            }
            let start = Instant::now();
            let mut polled = start;
            let mut pump = Duration::ZERO;
            for draw in 0..count {
                P4_DRAW.with(|v| v.set(Some((block, draw))));
                let mut before = std::mem::take(&mut self.motion_spare);
                before.clone_from(&motion);
                self.motion_before = Some(before);
                self.motion_reset = false;
                self.trace_cut = false;
                self.between_allowed = false;
                self.lit_again = false;
                self.light_drawn_again = false;
                self.p2_recorded = false;
                self.p4_draw_once(frame, blended, true)?;
                if self.p4_displayed || !self.p2_recorded || self.p2_resources != resources {
                    return Err("P4 presentation, reuse or resource drift during replay".into());
                }
                if polled.elapsed() >= Duration::from_millis(500) {
                    let at = Instant::now();
                    if crate::window::p4_poll() {
                        self.p4_drain()?;
                        return Err("P4 closing the window".into());
                    }
                    polled = Instant::now();
                    pump += polled.duration_since(at);
                }
            }
            self.p4_drain()?;
            let wall = start.elapsed();
            if self.p4_rows()? != first + count as usize || wall <= pump {
                return Err("P4 frame count or monotonic interval mismatch".into());
            }
            eprintln!("[p4-block] block={block} game_frame={game} draws={count} elapsed_ns={} wall_ns={} pump_ns={} first_row={first} offscreen=1 swapchain_present=0 devices={devices} outputs={count}",
                      (wall-pump).as_nanos(), wall.as_nanos(), pump.as_nanos());
        }
        // Read the final slots while the stage and device association still
        // match their original submissions. No GPU work is issued here.
        if let Some(worker) = self.p2_child.as_mut() {
            worker.p4_finish_queries()?;
        }
        self.p4_finish_queries()?;
        // All graphics submissions have retired. These images are private to the
        // renderer and no presentation operation has ever referenced them.
        for target in self.p4_targets.iter_mut().filter_map(Option::take) {
            self.gpu.destroy_image(&mut self.alloc, &target);
        }
        eprintln!("[p4-complete] game_frame={game} warmup={warmup} blocks=3 draws={draws}");
        Ok(())
    }

    pub fn render_blended(&mut self, frame: &Frame, blended: Option<&dyn Blend>, show: bool) -> Result<()> {
        let Some(config) = self.p4_config else {
            return self.p4_draw_once(frame, blended, show);
        };
        if p4_done() {
            return Ok(());
        }
        self.p2_recorded = false;
        self.p4_draw_once(frame, blended, show)?;
        if frame.number < config.frame || (frame.number == config.frame && !show) {
            return Ok(());
        }
        let result = if frame.number == config.frame {
            self.p4_fixed(frame, blended, config)
        } else {
            Err(format!("P4 missed requested game frame {}", config.frame))
        };
        P4_DRAW.with(|v| v.set(None));
        let code = match result {
            Ok(()) => 0,
            Err(reason) => {
                eprintln!("[p4-error] {reason}");
                if reason.starts_with("[p3-stopped]") { return Err(reason); }
                4
            }
        };
        P4_EXIT.with(|v| v.set(Some(code)));
        Ok(())
    }
}
