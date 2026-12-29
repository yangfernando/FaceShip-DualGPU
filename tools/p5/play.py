"""Layer P5 native pacing and verified fixed DLSS-G controls onto the P4 Next renderer."""
from pathlib import Path

HERE=Path(__file__).resolve().parent


def once(s,anchor,value):
    if s.count(anchor)!=1:
        raise ValueError(f"play: expected one {anchor[:85]!r} in renderer source, found {s.count(anchor)}")
    return s.replace(anchor,value)


def render(s):
    s=once(s,"pub struct Renderer {","""pub struct Renderer {
    p5_fraction: Option<f32>,
    p5_presents: u64,""")
    s=once(s,"        let mut renderer = Renderer {","""        let mut renderer = Renderer {
            p5_fraction: None, p5_presents: 0,""")
    anchor="    pub fn log_blend(&mut self, t: f32) {"
    s=once(s,anchor,anchor+"\n        self.p5_fraction = Some(t);")
    anchor="        let game = matches!(pass, Pass::Game);"
    s=once(s,anchor,anchor+"""
        let p5_t = if game { self.p5_fraction.take() } else { None };
        if game { self.p2_recorded=false; }""")
    anchor="            let pictures = self.framegen.as_mut().map_or(1, |framegen| framegen.presented(sc, generated));"
    s=once(s,anchor,anchor+"""
            if crate::p5_logging() && game && !self.gpu.p2_worker && handed_over {
                self.p5_presents += 1;
                #[cfg(windows)]
                crate::p5_focus(self.p5_presents);
                let fg = self.framegen.as_ref().is_some_and(|g|g.working(Some(sc)));
                let (reported,status) = self.framegen.as_ref().map_or((0,0),|g|g.p5_count());
                let fraction = p5_t.unwrap_or(-1.0);
                let interpolated = p5_t.is_some_and(|t|t>0.0 && t<1.0);
                let traced = self.p2_recorded;
                let reused = !traced && self.traced_views.is_some();
                eprintln!("[p5-present] seq={} us={} game_frame={} picture={} t={fraction:.9} interpolated={} traced={} reused={} fg={} armed={} reported={reported} status={status}",
                    self.p5_presents, sb4_perf::now_us(), frame.number, frame.picture, interpolated as u8,
                    traced as u8, reused as u8, fg as u8, generated as u8);
            }""")
    return s


def window(s):
    # Apply the optional native rendering budget only at the scheduling boundary.
    # Do not change the simulation tick, input cadence, VSync or monitor settings.
    s=once(s,"let refresh = f64::from(self.menu.refresh_rate.unwrap_or(60).clamp(60, 1000));",
           """let refresh = f64::from(crate::p5_refresh(self.menu.refresh_rate,
            self.pace.interpolate && !self.renderer.generates_frames()));""")
    anchor="    let mut menu = Menu::new(&options, in_vr, renderer.max_texture_side(), refresh_rate, renderer.hdr(), renderer.gpu_names().to_vec());"
    return once(s,anchor,"""    if crate::p5_logging() {
        let fg=renderer.generates_frames();
        let budget=crate::p5_refresh(refresh_rate,pace.interpolate && !fg);
        eprintln!("[p5-clock] nominal_hz=60 refresh_hz={} interpolate={} fg={} budget_hz={budget}",
            refresh_rate.unwrap_or(0),pace.interpolate as u8,fg as u8);
    }
"""+anchor)


def streamline(s):
    s=once(s, "            log_level: LOG_DEFAULT,", "            log_level: if crate::p5_dlss_debug(){2}else{LOG_DEFAULT},")
    s=once(s, "if kind < LOG_WARN || message.is_null() {",
           "if (kind < LOG_WARN && !crate::p5_dlss_debug()) || message.is_null() {")
    s=once(s, 'let what = if kind == LOG_WARN { "warning" } else { "error" };',
           'let what = if kind < LOG_WARN { "info" } else if kind == LOG_WARN { "warning" } else { "error" };')
    anchor="        if state.status & LASTING != 0 {"
    s=once(s,anchor,"""        if crate::p5_dlss_debug() {
            eprintln!("[p5-fg-state] us={} status={} reported={} max_generated={} minimum={} vsync={} dynamic={}",
                sb4_perf::now_us(), state.status, state.num_frames_actually_presented,
                state.num_frames_to_generate_max, state.min_width_or_height,
                state.is_vsync_support_available, state.is_dynamic_mfg_supported);
        }
"""+anchor)
    # Query the driver's ceiling exactly when switching on. Do not poll twice
    # during normal presentation: slDLSSGGetState consumes its frame counter.
    anchor="        let code = unsafe { (f.set_options)(&ViewportHandle::new(0), &DlssgOptions::new(mode)) };"
    s=once(s,anchor,"""        let mut options = DlssgOptions::new(mode);
        let mut limit = 0;
        if on {
            let requested = std::env::var("SB4_P5_FG").map_or(2, |v| v.parse::<u32>().unwrap_or(0));
            let mut caps: DlssgState = unsafe { std::mem::zeroed() };
            caps.base = Base::new(DLSSG_STATE, 4);
            let queried = unsafe { (f.get_state)(&ViewportHandle::new(0), &mut caps, std::ptr::null()) };
            if queried != OK {
                return Err(format!("DLSS-G capability query failed: {}",said(queried)));
            }
            limit=caps.num_frames_to_generate_max;
            options.num_frames_to_generate = p5_generated_frames(requested, limit)?;
        }
        let code = unsafe { (f.set_options)(&ViewportHandle::new(0), &options) };""")
    anchor="        self.mode.set(mode);"
    s=once(s,anchor,"""        if on && crate::p5_logging() {
            let factor = options.num_frames_to_generate + 1;
            eprintln!("[p5-fg] requested={factor} max_generated={limit} configured={factor}");
        }
"""+anchor)
    s=once(s,"pub(crate) struct Generated {","pub(crate) struct Generated {\n    pub p5_status:u32,")
    s=once(s,"Generated { pictures: 1, passing: None }","Generated { pictures: 1, passing: None, p5_status:0 }")
    s=once(s,"Generated { pictures: state.num_frames_actually_presented, passing }",
           "Generated { pictures: state.num_frames_actually_presented, passing, p5_status:state.status }")
    return s+"\n"+(HERE/"play_fg.rs").read_text(encoding="utf-8")


def generator(s):
    s=once(s,"impl FrameGen {","""impl FrameGen {
    pub(crate) fn p5_count(&self) -> (u32,u32) {
        match self { FrameGen::Dlss(nv)=>nv.p5_count, FrameGen::Fsr(_)=>(0,0) }
    }
""")
    s=once(s,"pub(crate) struct DlssGen {","pub(crate) struct DlssGen {\n    p5_count: (u32,u32),")
    s=once(s,"FrameGen::Dlss(DlssGen { dlss: streamline,",
           "FrameGen::Dlss(DlssGen { p5_count:(0,0), dlss: streamline,")
    s=once(s,"        let pictures = match generated {","""        self.p5_count=(0,0);
        let pictures = match generated {""")
    s=once(s,"                    if state.passing != self.passing {","""                    #[cfg(windows)]
                    { self.p5_count = (state.pictures,state.p5_status); }
                    if state.passing != self.passing {""")
    anchor='        eprintln!("[render] DLSS frame generation: {why}: shown without it");'
    return once(s,anchor,'        eprintln!("[p5-fg-error] {why}");\n'+anchor)


def patch(tree: Path):
    tree=tree.resolve()
    root=HERE.parents[1]
    if (tree/".git").exists() or any(tree.is_relative_to(root/p) for p in
             ("stock","upstream","build/p0","build/p2","build/p3","build/p4","build/p4-scan","build/p41","build/p4next")):
        raise ValueError("P5 play needs an isolated source archive")
    render_src=tree/"crates/render/src"
    hooks={
        render_src/"renderer.rs":render,render_src/"window/mod.rs":window,
        render_src/"window/win32.rs":lambda s:once(s,"        let focused = GetForegroundWindow() == hwnd;",
             "        crate::p5_window(hwnd,options.background);\n        let focused = GetForegroundWindow() == hwnd;"),
        render_src/"framegen.rs":generator,render_src/"kits/dlss.rs":streamline,
        render_src/"lib.rs":lambda s:s+"\n"+(HERE/"play_log.rs").read_text(encoding="utf-8"),
        tree/"game/app/src/warp.rs":lambda s:once(s,"    crate::shadow_swap::frame_ends();",
             "    crate::shadow_swap::frame_ends();\n    sb4_render::p5_logic();"),
    }
    if not all(path.resolve().is_relative_to(tree) for path in hooks):
        raise ValueError("P5 play source outside tree")
    result={path:hook(path.read_text(encoding="utf-8")) for path,hook in hooks.items()}
    for path,s in result.items():
        path.write_text(s,encoding="utf-8",newline="\n")
