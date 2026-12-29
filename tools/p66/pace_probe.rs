// Temporary pacing experiment. A turn follows the frame through repeated
// holds. behind is sampled before keep_up() can change it at release.
struct P66Turn {
    immediate: bool,
    behind: bool,
    interpolating: bool,
    fast: bool,
    fixed: bool,
    frozen: bool,
    vr: bool,
    eligible: bool,
    planned: Instant,
    held: u32,
    first_hold: Option<Instant>,
}

impl P66Turn {
    fn begin(pace: &Pace, frame: &Frame, received: Instant, planned: Instant, vr: bool)
        -> (Instant, Option<Self>)
    {
        static MODE: std::sync::OnceLock<Option<(bool, bool)>> = std::sync::OnceLock::new();
        let Some((immediate, frozen)) = *MODE.get_or_init(|| {
            let immediate = match std::env::var("SB4_P66_PACE").as_deref() {
                Ok("observe") => false,
                Ok("immediate") => true,
                _ => return None,
            };
            Some((immediate, std::env::var_os("SB4_P4_FRAME").is_some()))
        }) else {
            return (planned, None);
        };
        let fixed = pace.fixed.is_some();
        let eligible = !frozen && !fixed && !pace.fast && !vr
            && pace.behind && pace.interpolate && frame.due.is_some();
        let applied = if immediate && eligible { received } else { planned };
        let turn = Self {
            immediate, behind: pace.behind, interpolating: pace.interpolate,
            fast: pace.fast, fixed, frozen, vr, eligible, planned,
            held: 0, first_hold: None,
        };
        (applied, Some(turn))
    }

    fn release(self, frame: &Frame, received: Instant, applied: Instant,
               split: bool, modal: bool, minimized: bool) {
        let now = Instant::now();
        let release_us = sb4_perf::now_us();
        let elapsed = now.saturating_duration_since(received).as_micros() as u64;
        // The global epoch may have been established only by this first call.
        let received_us = release_us.saturating_sub(elapsed);
        let actual_us = release_us - received_us;
        let held_us = self.first_hold.map_or(0, |at|
            now.saturating_duration_since(at).as_micros() as u64).min(actual_us);
        let planned_us = self.planned.saturating_duration_since(received).as_micros();
        let applied_us = applied.saturating_duration_since(received).as_micros();
        let mode = if self.immediate { "immediate" } else { "observe" };
        // Format once to avoid a redirected stderr write per numeric field.
        let line = format!(
            "[p66-pace] game_frame={} mode={mode} behind={} interpolating={} fast={} fixed={} frozen={} due={} eligible={} planned_us={planned_us} applied_us={applied_us} received_us={received_us} release_us={release_us} actual_us={actual_us} held={} held_us={held_us} split={} modal={} minimized={} show={} vr={}",
            frame.number, self.behind as u8, self.interpolating as u8, self.fast as u8,
            self.fixed as u8, self.frozen as u8, frame.due.is_some() as u8, self.eligible as u8,
            self.held, split as u8, modal as u8, minimized as u8, shows(frame) as u8, self.vr as u8,
        );
        eprintln!("{line}");
    }
}
