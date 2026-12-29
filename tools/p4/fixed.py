"""Install fixed-work replay only in an isolated P4 copy, after P3 and before telemetry."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"fixed: expected one anchor {key[:90]!r}, got {text.count(key)}")
    return text.replace(key, value)


def patch_renderer(text):
    text = once(text, "pub struct Renderer {", """pub struct Renderer {
    p4_config: Option<P4Config>,
    p4_targets: [Option<Image>; FRAMES_IN_FLIGHT],
    p4_displayed: bool,""")
    text = once(text, "let mut renderer = Renderer {", """let mut renderer = Renderer {
            p4_config: None, p4_targets: std::array::from_fn(|_| None), p4_displayed: false,""")
    text = once(text, "Self::p3_init(window, size, validation, settings, overlay, host).inspect_err",
                """Self::p3_init(window, size, validation, settings, overlay, host).and_then(|mut renderer| {
            renderer.p4_prepare()?;
            Ok(renderer)
        }).inspect_err""")
    text = once(text, "pub fn render_blended(&mut self, frame:", "fn p4_draw_once(&mut self, frame:")
    text = once(text, "if game && self.gpu.p2_mirror { self.p2_resources=",
                "if game && (self.gpu.p2_mirror || self.p4_config.is_some()) { self.p2_resources=")
    text = once(text, "if !self.gpu.p2_worker && game && show && !self.unseen && first_shown.is_some() {",
                """let fixed = game && p4_index().is_some();
        let offscreen = fixed && !self.gpu.p2_worker;
        if !fixed && !self.gpu.p2_worker && game && show && !self.unseen && first_shown.is_some() {""")
    text = once(text, "let lit_again = game && show && self.lit_again;", """if fixed {
            if first_time || !show || between || dump_this || self.motion_on || self.upscale.is_some() {
                return Err("P4 replay unexpectedly needs an upload, upscaler, or alternate draw".into());
            }
            self.lit_again = false;
            self.upscaled_last = true;
        }
        let lit_again = game && show && self.lit_again;""")
    text = once(text, "self.p2_seen = (show || dump_this) && !between && !lit_again;",
                "self.p2_seen = fixed || ((show || dump_this) && !between && !lit_again);")
    # Keep the existing resolve/filter, output blit or present pass, and compositing.
    # The slot-private destination is real, but never a swapchain image.
    text = once(text, "let shown_here = target.is_some() && self.swapchain.is_some() && !presented;",
                "let shown_here = (offscreen || (target.is_some() && self.swapchain.is_some())) && !presented;")
    text = once(text, "let shown = match (target, &self.swapchain, presented) {", """let fixed_shown = if offscreen && !presented {
                        Some(self.p4_output(f)?)
                    } else { None };
                    let shown = match (target, &self.swapchain, presented) {""")
    text = once(text, """                        _ => None,
                    };
                    if let Some(sc) = shown {""", """                        _ => fixed_shown,
                    };
                    if let Some(sc) = shown {""")
    text = once(text, "let presented_in = if target.is_some() { presenting.elapsed() } else { Duration::ZERO };",
                """if fixed && (target.is_some() || !self.p2_recorded || self.traced_views.is_none()
            || (offscreen && !presented) || (self.gpu.p2_worker && presented)) {
            return Err("P4 expected a fresh trace and exactly one primary offscreen output".into());
        }
        self.p4_displayed = presented && target.is_some();
        let presented_in = if target.is_some() { presenting.elapsed() } else { Duration::ZERO };""")
    text = once(text, "let pictures: Vec<Image> = self.ui_pictures.iter_mut().filter_map(Option::take).collect();",
                """let pictures: Vec<Image> = self.ui_pictures.iter_mut().chain(self.p4_targets.iter_mut()).filter_map(Option::take).collect();""")
    return text + "\n" + (HERE / "fixed.rs").read_text(encoding="utf-8")


def patch_window(text):
    text = once(text, "    APP.with(|app| app.try_borrow_mut().ok().and_then(|mut app| app.as_mut().map(f)))",
                """    let result = APP.with(|app| app.try_borrow_mut().ok().and_then(|mut app| app.as_mut().map(f)));
    // At this point the APP borrow has been released. The normal shutdown can
    // access the renderer, settle both devices, write logs, and finish any save.
    if result.is_some() && let Some(code) = crate::renderer::p4_take_exit() {
        shutdown(code);
    }
    result""")
    text = once(text, "            // Those left wait for a message of their own,", """            if crate::renderer::p4_done() { break; }
            // Those left wait for a message of their own,""")
    return text + """
#[cfg(windows)]
pub(crate) fn p4_poll() -> bool { win32::p4_poll() }
#[cfg(not(windows))]
pub(crate) fn p4_poll() -> bool { false }
"""


def patch_win32(text):
    proc = 'unsafe extern "system" fn window_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {'
    text = once(text, proc, proc + """
    // PeekMessage may deliver synchronous messages while APP is mutably borrowed.
    // Defer any close until the in-flight renderer slots have retired.
    if crate::renderer::p4_index().is_some() && matches!(msg, WM_CLOSE | WM_DESTROY | WM_EXIT | WM_ENDSESSION) {
        P4_CLOSED.store(true, std::sync::atomic::Ordering::Relaxed);
        return 0;
    }""")
    return text + """
static P4_CLOSED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);

pub(super) fn p4_poll() -> bool {
    // Never dispatch WM_FRAMES, input, or timer callbacks inside a frozen draw.
    let mut msg: MSG = unsafe { std::mem::zeroed() };
    for wanted in [WM_CLOSE, WM_EXIT, WM_PAINT] {
        if unsafe { PeekMessageW(&mut msg, std::ptr::null_mut(), wanted, wanted, PM_REMOVE) } != 0 {
            if msg.message != WM_PAINT { return true; } // Includes WM_QUIT.
            unsafe { DispatchMessageW(&msg); }
        }
    }
    P4_CLOSED.load(std::sync::atomic::Ordering::Relaxed)
}
"""


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree / ".git").exists() or tree in (root / "upstream", root / "stock", root / "build/p2/src", root / "build/p3/src"):
        raise ValueError("fixed replay requires an isolated archive")
    src = tree / "crates/render/src"
    patches = {
        "renderer.rs": patch_renderer,
        "window/mod.rs": patch_window,
        "window/win32.rs": patch_win32,
        "stats.rs": lambda s: once(s, "impl FrameLog {", """impl FrameLog {
    pub(crate) fn p4_count(&self) -> usize { self.rows.len() }"""),
        "gpu.rs": lambda s: once(s, "if self.p3_bridge.is_some() { 10_000_000_000 }",
                                  "if self.p3_bridge.is_some() || crate::renderer::p4_index().is_some() { 10_000_000_000 }"),
    }
    for file, transform in patches.items():
        path = src / file
        if not path.resolve().is_relative_to(tree):
            raise ValueError(f"fixed: unexpected path {path}")
        path.write_text(transform(path.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
