// Native dual-GPU pacing. Only the optional wait for the game's *next*
// picture changes. The stock lead estimator still observes every arrival.
// The renderer already has hysteresis for raising the interpolation budget.
// Require its latest count and the prior decision to agree on one picture.
struct P67Config {
    native: bool,
    detailed: bool,
    frozen: bool,
}

fn p67_config() -> &'static P67Config {
    static CONFIG: std::sync::OnceLock<P67Config> = std::sync::OnceLock::new();
    CONFIG.get_or_init(|| P67Config {
        native: std::env::var_os("SB4_P67_PACE").is_none_or(|v| v == "native"),
        detailed: std::env::var("SB4_P67_LOG").as_deref() == Ok("1"),
        frozen: std::env::var_os("SB4_P4_FRAME").is_some(),
    })
}

#[derive(Clone, Copy, Default)]
struct P67Gate {
    behind: bool,
    fitting: u32,
    interpolating: bool,
    fast: bool,
    fixed: bool,
    frozen: bool,
    due: bool,
    native: bool,
    paused: bool,
    split: bool,
    modal: bool,
    minimized: bool,
    show: bool,
    vr: bool,
    limited: bool,
}

impl P67Gate {
    fn eligible(self) -> bool {
        self.native && self.behind && self.fitting == 1 && self.interpolating
            && self.due && self.show && !self.fast && !self.fixed && !self.frozen
            && !self.paused && !self.split && !self.modal && !self.minimized
            && !self.vr && !self.limited
    }

    fn start(self, enabled: bool, received: Instant, planned: Instant) -> Instant {
        if enabled && self.eligible() { received } else { planned }
    }
}

struct P67Turn {
    gate: P67Gate,
    planned: Instant,
    first_hold: Option<Instant>,
    held: u32,
}

#[derive(Default)]
struct P67Stats {
    seq: u64,
    eligible: u64,
    applied: u64,
    saved: u64,
    last: Option<(bool, bool, bool, bool)>,
}

impl App {
    fn p67_turn(&self, frame: &Frame, received: Instant, planned: Instant, modal: bool, minimized: bool) -> P67Turn {
        let pace = &self.pace;
        let graphics = &self.menu.settings.graphics;
        let gate = P67Gate {
            behind: pace.behind,
            fitting: pace.traced_shown.unwrap_or(0),
            interpolating: pace.interpolate,
            fast: pace.fast,
            fixed: pace.fixed.is_some(),
            frozen: p67_config().frozen,
            due: frame.due.is_some(),
            native: crate::p3_bridge::enabled() && self.renderer.traces_some()
                && graphics.upscaler == sb4_settings::Upscaler::Off
                && graphics.frame_generation == sb4_settings::FrameGeneration::Off,
            paused: self.menu.still_since.is_some() || self.menu.menu.is_open()
                || self.menu.quiet || self.menu.leaving,
            split: pace.split,
            modal,
            minimized,
            show: shows(frame),
            vr: self.in_vr,
            // App::due can suppress presentation before next_show. Keep the
            // original start whenever that cap has yet to allow a picture.
            limited: pace.min_interval.is_some() && pace.next_show > received,
        };
        P67Turn {gate, planned, first_hold: None, held: 0}
    }
}

impl P67Stats {
    fn release(&mut self, turn: P67Turn, game_frame: u64, received: Instant, start: Instant) {
        let cfg = p67_config();
        let g = turn.gate;
        let eligible = g.eligible();
        let applied = eligible && cfg.native;
        let planned_us = turn.planned.saturating_duration_since(received).as_micros() as u64;
        let applied_us = start.saturating_duration_since(received).as_micros() as u64;
        self.seq += 1;
        self.eligible += eligible as u64;
        self.applied += applied as u64;
        // Nominal scheduled time removed, not a measured improvement in FPS.
        self.saved += planned_us.saturating_sub(applied_us);
        let state = (g.behind, g.fitting == 1, g.native, g.paused);
        let changed = self.last.replace(state) != Some(state);
        if !(cfg.detailed || changed || self.seq.is_multiple_of(120)) { return; }
        let now = Instant::now();
        let release_us = sb4_perf::now_us();
        let received_us = release_us.saturating_sub(now.saturating_duration_since(received).as_micros() as u64);
        let actual_us = release_us - received_us;
        let held_us = turn.first_hold.map_or(0, |t| now.saturating_duration_since(t).as_micros() as u64).min(actual_us);
        let mode = if cfg.native { "native" } else { "legacy" };
        // Preformat once to avoid a redirected stderr write per field.
        let line = format!(
            "[p67-pace] game_frame={game_frame} mode={mode} behind={} fitting={} interpolating={} fast={} fixed={} frozen={} due={} native={} paused={} split={} modal={} minimized={} show={} vr={} limited={} eligible={} applied={} planned_us={planned_us} applied_us={applied_us} received_us={received_us} release_us={release_us} actual_us={actual_us} held={} held_us={held_us} seq={} eligible_total={} applied_total={} saved_total_us={}",
            g.behind as u8, g.fitting, g.interpolating as u8, g.fast as u8, g.fixed as u8,
            g.frozen as u8, g.due as u8, g.native as u8, g.paused as u8, g.split as u8,
            g.modal as u8, g.minimized as u8, g.show as u8, g.vr as u8, g.limited as u8,
            eligible as u8, applied as u8, turn.held, self.seq, self.eligible, self.applied, self.saved
        );
        eprintln!("{line}");
    }
}

#[cfg(test)]
mod p67_pace_tests {
    use super::*;

    #[test]
    fn bypass_only_a_stable_native_single_picture_turn() {
        let received = Instant::now();
        let planned = received + Duration::from_millis(4);
        let gate = P67Gate {
            behind:true, fitting:1, interpolating:true, due:true, native:true, show:true,
            ..Default::default()
        };
        assert_eq!(gate.start(true, received, planned), received);
        assert_eq!(gate.start(false, received, planned), planned);
        for other in [
            P67Gate { behind:false, ..gate }, P67Gate { fitting:2, ..gate },
            P67Gate { fitting:0, ..gate }, P67Gate { fast:true, ..gate },
            P67Gate { fixed:true, ..gate }, P67Gate { frozen:true, ..gate },
            P67Gate { interpolating:false, ..gate }, P67Gate { native:false, ..gate },
            P67Gate { split:true, ..gate }, P67Gate { due:false, ..gate },
            P67Gate { paused:true, ..gate }, P67Gate { modal:true, ..gate },
            P67Gate { minimized:true, ..gate }, P67Gate { vr:true, ..gate },
            P67Gate { show:false, ..gate }, P67Gate { limited:true, ..gate },
        ] {
            assert_eq!(other.start(true, received, planned), planned);
        }
    }
}
