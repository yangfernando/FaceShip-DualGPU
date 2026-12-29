"""Install real bounce ownership and continuation handling after P2 and the P3 bridge."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"Expected exactly one P3 dispatch anchor: {key!r}")
    return text.replace(key, value)


def patch(tree: Path):
    tree = tree.resolve()
    src = tree / "crates/render/src"
    trace, timer = src / "trace.rs", src / "p2_split_timer.rs"
    if ((tree / ".git").exists() or tree == HERE.parents[1] / "build/p2/src"
            or not all(path.resolve().is_relative_to(tree) for path in (trace, timer))):
        raise ValueError("P3 requires an isolated, P2-patched archive")
    rust, ticks = [p.read_text(encoding="utf-8") for p in (trace, timer)]
    body = (HERE / "dispatch.rs").read_text(encoding="utf-8").rstrip()
    bounds = (HERE / "dispatch_bounds.rs").read_text(encoding="utf-8")
    rust = once(rust, """        options: Options,
    ) -> Result<()> {
        let Some(rt) = gpu.ray_tracing.as_ref() else {""",
                """        options: Options,
    ) -> Result<vk::CommandBuffer> {
        let p3_active = crate::p3_bridge::enabled();
        let p3_worker = p3_active && gpu.p2_worker;
        if p3_active && gpu.p3_bridge.is_none() {
            return Err("P3 requested without a live device pair".into());
        }
        let Some(rt) = gpu.ray_tracing.as_ref() else {""")
    rust = once(rust, "        let p2_percent = p2_percentage()?;",
                """        let p2_percent = p2_percentage()?;
        if p3_active && p2_percent == 0 {
            return Err("P3 requires a nonzero row partition".into());
        }""")
    rust = once(rust, "        if options.denoise || between {\n            self.make_history",
                "        if !p3_worker && (options.denoise || between) {\n            self.make_history")
    rust = once(rust, "if self.p2_split_timer.is_some() && p2_selected(scene.p2_game_frame)?",
                "if !p3_worker && self.p2_split_timer.is_some() && p2_selected(scene.p2_game_frame)?")
    # Original timing block medians are meaningful on the primary only in P3.
    # The worker does not execute temporal/filter/finish or write their timestamps.
    rust = once(rust, "            timer: Timer::new(gpu),",
                "            timer: if crate::p3_bridge::enabled() && gpu.p2_worker { None } else { Timer::new(gpu) },")
    rust = once(rust, """        let mut timer = self.timer.take();
        let mut mark = |n: usize| {
            if let Some(t) = timer.as_mut() {
                if n == 0 {""", """        let mut p3_cmd = cmd;
        let mut mark = |n: usize| {
            if let Some(t) = self.timer.as_mut() {
                if n == 0 {""")
    anchor = "                    if n != 2 {\n                        d.cmd_dispatch(cmd,"
    rust = once(rust, anchor, body + "\n" + anchor)
    rust = once(rust, "        self.copy_emits(gpu, cmd, scene);",
                """        // A P3 dispatch has submitted the input command buffer.
        // All remaining work, including query #8, goes into its continuation.
        let cmd = p3_cmd;
        if p3_active && let Some(t) = self.timer.as_mut() {
            t.mark(d, cmd, f, 8);
        }
        self.copy_emits(gpu, cmd, scene);""")
    rust = once(rust, """        self.timer = timer;
        let denoised = self.denoise(gpu, cmd, f, scene, &constants, options);
        denoised?;""",
                """        if !p3_worker {
            self.denoise(gpu, cmd, f, scene, &constants, options)?;
        }
        // The offscreen worker keeps its own direct/layer/openness state. Its
        // 'shown' textures retain their zero-depth clear from make_targets,
        // so raster draws never sample a partially traced or stale GI history.""")
    rust = once(rust, """        self.between = options.between && !options.denoise;
        self.last = options.denoise || self.between;
        Ok(())""", """        self.between = !p3_worker && options.between && !options.denoise;
        self.last = !p3_worker && (options.denoise || self.between);
        Ok(cmd)""")
    # Query endpoints change meaning when there is only one owner per band.
    # Distinct output prevents P2 tooling treating these as two local timings.
    marker = '        eprintln!("[p2-split] trace_frame='
    ticks = once(ticks, marker, """        if crate::p3_bridge::enabled() {
            eprintln!("[p3-timing] trace_frame={} game_frame={} worker={} slot={slot} pci={} audit={} local_us={:.6} tail_us={:.6} bits={} period_ns={ns} tick0={} tick1={} tick2={}",
                tag.trace_frame, tag.game_frame, gpu.p2_worker as u8, gpu.p2_pci, tag.audit as u8,
                us(0), us(1), gpu.timestamp_bits, ticks[0], ticks[1], ticks[2]);
            return;
        }
""" + marker)
    trace.write_text(rust + "\n" + bounds, encoding="utf-8", newline="\n")
    timer.write_text(ticks, encoding="utf-8", newline="\n")
