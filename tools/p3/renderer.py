"""Integrate worker-first submissions in an isolated P3 renderer after the P2 patches."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, before, after):
    n = text.count(before)
    if n != 1:
        raise ValueError(f"P3 renderer expected one anchor {before[:90]!r}, found {n}")
    return text.replace(before, after)


def device(text):
    text = once(text, "pub struct Gpu {", """pub struct Gpu {
    pub p3_bridge: Option<std::sync::Arc<std::sync::Mutex<crate::p3_bridge::P3Bridge>>>,""")
    text = once(text, "        Ok(Gpu {", """        Ok(Gpu {
            p3_bridge: None,""")
    text = once(text, 'let target = if worker { "03:00.0" } else { "01:00.0" };',
                'let target = if worker ^ p3_reverse_pci() { "03:00.0" } else { "01:00.0" };')
    exts = "let mut device_exts = vec![ash::khr::swapchain::NAME.as_ptr(), ash::khr::push_descriptor::NAME.as_ptr()];"
    text = once(text, exts, exts + """
        if crate::p3_bridge::enabled() {
            if !p2_mirror || !has(ash::ext::external_memory_host::NAME) {
                return Err(format!("P3 needs mirrored devices with VK_EXT_external_memory_host on {p2_pci}"));
            }
            device_exts.push(ash::ext::external_memory_host::NAME.as_ptr());
        }""")
    # Gpu::drop also runs on partial initialization failure. No bridge is installed
    # for the single-device path. Destroy its resources before the VkDevice.
    text = once(text, "            self.device.destroy_device(None);", """            if self.p3_bridge.is_some() {
                crate::p3_bridge::detach(self);
            }
            self.device.destroy_device(None);""")
    text = once(text, "sc.handle, u64::MAX, acquired, vk::Fence::null(), &mut index",
                "sc.handle, self.p3_timeout(), acquired, vk::Fence::null(), &mut index")
    text = once(text, "acquire_next_image(sc.handle, u64::MAX,", "acquire_next_image(sc.handle, self.p3_timeout(),")
    return text + """
pub(crate) fn p3_reverse_pci() -> bool {
    crate::p3_bridge::enabled() && std::env::var("SB4_P3_REVERSE").as_deref() == Ok("1")
}

impl Gpu {
    pub(crate) fn p3_timeout(&self) -> u64 {
        if self.p3_bridge.is_some() { 10_000_000_000 } else { u64::MAX }
    }
}
"""


def trace_result(text):
    # Carry the replacement command buffer all the way to render_pass_now. After
    # a failed export/import the previous buffer might have been submitted already.
    first = text.index("    fn trace_frame(")
    second = text.index("    fn trace_scene(", first)
    end = text.index("    /// The turn from where the game's main light", second)
    frame = text[first:second]
    scene = text[second:end]
    for kind in ("cmd: vk::CommandBuffer,", ") -> Vec<Traced> {"):
        replacement = "cmd: &mut vk::CommandBuffer," if kind.startswith("cmd") else ") -> Result<Vec<Traced>> {"
        frame = once(frame, kind, replacement)
        scene = once(scene, kind, replacement)
    frame = once(frame, "if !self.tracing_wanted() {", """if !self.tracing_wanted() {
            if self.gpu.p3_bridge.is_some() {
                return Err("P3 requires path tracing to remain enabled".into());
            }""")
    frame = once(frame, "return Vec::new();", "return Ok(Vec::new());")
    frame = once(frame, "before, seen, reconstruct);", "before, seen, reconstruct)?;")
    frame = once(frame, "tracer.neutral_guides(&self.gpu, &mut self.alloc, cmd, extent)",
                 "tracer.neutral_guides(&self.gpu, &mut self.alloc, *cmd, extent)")
    frame = once(frame, "\n        traced\n    }", "\n        Ok(traced)\n    }")
    scene = once(scene, "if self.tracer.is_none() {", """let p3 = self.gpu.p3_bridge.is_some();
        if self.tracer.is_none() {""")
    scene = once(scene, "Some(Ok(false)) | None => return Vec::new(),", """Some(Ok(false)) | None if p3 => return Err("P3 tracer is not ready".into()),
            Some(Ok(false)) | None => return Vec::new(),""")
    scene = scene.replace('eprintln!("[render] path tracing is off: {e}");',
                          'if p3 { return Err(e); }\n                eprintln!("[render] path tracing is off: {e}");')
    scene = scene.replace("return Vec::new()", "return Ok(Vec::new())")
    scene = scene.replace("return traced;", "return Ok(traced);")
    scene = once(scene, "return self.traced_kept.as_ref().map(|(_, traced)| traced.clone()).unwrap_or_default();",
                 "return Ok(self.traced_kept.as_ref().map(|(_, traced)| traced.clone()).unwrap_or_default());")
    scene = once(scene, "match self.find_scene(f, frame, blocks, blended, before) {",
                 "Ok(match self.find_scene(f, frame, blocks, blended, before) {")
    scene = once(scene, """match tracer.record(&self.gpu, &mut self.alloc, cmd, f, &scene, extent, options) {
                    Ok(()) => {""", """match tracer.record(&self.gpu, &mut self.alloc, *cmd, f, &scene, extent, options) {
                    Ok(next) => {
                        if next == vk::CommandBuffer::null() || (p3 && next == *cmd) {
                            return Err("P3 missing continuation after trace".into());
                        }
                        *cmd = next;""")
    scene = once(scene, "                        self.trace_fails(&e);", """                        if p3 { return Err(e); }
                        self.trace_fails(&e);""")
    scene = once(scene, "\n        }\n    }\n\n", "\n        })\n    }\n\n")
    return text[:first] + frame + scene + text[end:]


def renderer(text):
    text = trace_result(text)
    text = once(text, """    pub fn new(
        window: crate::gpu::NativeWindow, size: (u32,u32), validation: bool,""", """    fn p3_init(
        window: crate::gpu::NativeWindow, size: (u32,u32), validation: bool,""")
    text = once(text, """        if !mirror {
            return Self::p2_device""", """        if crate::p3_bridge::enabled() {
            if !mirror || !std::env::var("SB4_P2_SPLIT").ok().and_then(|v| v.parse::<u32>().ok())
                .is_some_and(|p| (1..=99).contains(&p)) {
                return Err("P3 requires SB4_P2_MIRROR=1 and SB4_P2_SPLIT in 1..99".into());
            }
        }
        if !mirror {
            return Self::p2_device""")
    text = once(text, "        master.p2_child = Some(worker);", """        if crate::p3_bridge::enabled() {
            crate::p3_bridge::install(&mut master.gpu, &mut worker.gpu)?;
            if master.gpu.p3_bridge.is_none() || worker.gpu.p3_bridge.is_none() {
                return Err("P3 bridge not installed on both GPUs".into());
            }
            eprintln!("[p3-ready] primary={} worker={} reverse={}", master.gpu.p2_pci,
                      worker.gpu.p2_pci, crate::gpu::p3_reverse_pci());
        }
        master.p2_child = Some(worker);""")
    text = once(text, """        if self.p2_child.is_none() {
            return self.p2_draw""", """        if self.gpu.p3_bridge.is_some() {
            return self.p3_pair(frame, blended, show).map_err(|e| {
                eprintln!("[p3-error] game={} draw={} {e}", frame.number, self.p2_draws);
                self.p3_release_pair("error");
                format!("[p3-stopped] {e}")
            });
        }
        if self.p2_child.is_none() {
            return self.p2_draw""")
    text = once(text, "let whole = self.frames[f].cmd;", "let mut whole = self.frames[f].cmd;")
    text = once(text, """        let traced = if game { self.trace_frame(cmd, f, frame, blocks, blended, motion_before.as_deref(), self.p2_seen) } else { Vec::new() };""",
                """        let p3 = game && self.gpu.p3_bridge.is_some();
        if p3 {
            if scene.is_some() || keeping.is_some() || cmd != whole || self.upscale.is_some() {
                return Err("P3 cannot hand off a cached scene or an upscaled draw".into());
            }
            if !self.gpu.p2_worker {
                self.p3_worker_first(frame, blended, show)?;
            }
        }
        let traced = if game {
            self.trace_frame(&mut cmd, f, frame, blocks, blended, motion_before.as_deref(), self.p2_seen)?
        } else { Vec::new() };
        if p3 {
            // Only the continuation can be submitted below. Its fence also retires
            // all earlier submissions on this device's graphics queue for slot f.
            whole = cmd;
            if !self.gpu.p2_worker {
                self.p3_check_pair(frame.number)?;
            }
        }""")
    for fences in ("fences", "&[self.frames[before].fence]"):
        text = once(text, f"wait_for_fences({fences}, true, u64::MAX)",
                    f"wait_for_fences({fences}, true, self.gpu.p3_timeout())")
    text = text.replace("wait_for_fences(&[self.frames[f].fence], true, u64::MAX)",
                        "wait_for_fences(&[self.frames[f].fence], true, self.gpu.p3_timeout())")
    text = once(text, '        sb4_perf::closing("the graphics card is idle");',
                '''        // Both devices have finished their normal audit flush by this point.
        // The upstream fast exit intentionally skips Drop, so release the bridge here.
        self.p3_release_pair("normal");
        sb4_perf::closing("the graphics card is idle");''')
    return text + "\n" + (HERE / "renderer_pair.rs").read_text(encoding="utf-8")


def window(text):
    # App::fail still owns the mutable APP borrow. Calling the stock shutdown
    # here loses access to the renderer and falls back to Windows DLL shutdown.
    # Only errors already drained by p3_pair are allowed through this branch.
    return once(text, """        WAITING.store(0, Ordering::Relaxed);
        fail(message)""", """        WAITING.store(0, Ordering::Relaxed);
        if crate::p3_bridge::enabled() && message.starts_with("rendering: [p3-stopped] ") {
            eprintln!("error: {message}");
            sb4_input::stop_rumble();
            platform::leave_fullscreen();
            self.platform.hide();
            if let Some(host) = HOST.get() {
                host.before_exit();
            }
            sb4_input::steam::give_back();
            eprintln!("[p3-exit] reason=render_error detached=true saved=true code=1");
            platform::end_now(1);
            std::process::exit(1);
        }
        fail(message)""")


def patch(tree: Path):
    tree = tree.resolve()
    if (tree / ".git").exists() or tree in (HERE.parents[1] / "stock", HERE.parents[1] / "upstream"):
        raise ValueError("P3 renderer requires an isolated source archive")
    src = tree / "crates/render/src"
    for name, transform in (("gpu.rs", device), ("renderer.rs", renderer), ("window/mod.rs", window)):
        file = src / name
        if not file.resolve().is_relative_to(tree):
            raise ValueError(f"source outside P3 tree: {file}")
        file.write_text(transform(file.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
