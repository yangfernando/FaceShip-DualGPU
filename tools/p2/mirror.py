"""P2 same-process mirror. Apply to a fresh FaceShip v1.1.4 source archive."""
from pathlib import Path


HERE = Path(__file__).resolve().parent


def transformed(path, changes, template):
    source = path.read_text(encoding="utf-8")
    for anchor, replacement in changes:
        if source.count(anchor) != 1:
            raise ValueError(f"{path.name}: expected one occurrence of {anchor!r}")
        source = source.replace(anchor, replacement)
    return source + "\n" + (HERE / template).read_text(encoding="utf-8")


def patch(tree: Path):
    tree = tree.resolve()
    if (tree / ".git").exists():
        raise ValueError("mirror.py needs a disposable archive, not a checkout")
    source = tree / "crates/render/src"
    gpu = source / "gpu.rs"
    renderer = source / "renderer.rs"
    for path in (gpu, renderer):
        if not path.resolve().is_relative_to(tree):
            raise ValueError(f"path outside working copy: {path}")
    new_gpu = transformed(gpu, [
        ("pub struct Gpu {", """pub struct Gpu {
    pub p2_worker: bool,
    pub p2_mirror: bool,
    pub p2_pci: String,
    pub p2_uuid: [u8;16],
    pub p2_luid: Option<u64>,"""),
        ("        fg_queues: bool,", """        fg_queues: bool,
        p2_mirror: bool,
        p2_worker: bool,"""),
        ("let mut surface = match window.make_surface(&entry, &instance) {",
         """let mut surface = match if p2_worker { Ok(vk::SurfaceKHR::null()) } else { window.make_surface(&entry, &instance) } {"""),
        ('sb4_perf::milestone("window surface made, graphics cards listed");',
         """sb4_perf::milestone("window surface made, graphics cards listed");
        let devices = if p2_mirror {p2_select(&instance,&devices,p2_worker)?} else {devices};"""),
        ("let present = unsafe { surface_fn.get_physical_device_surface_support(pd,",
         "let present = p2_worker || unsafe { surface_fn.get_physical_device_surface_support(pd,"),
        ("let timestamp_bits = unsafe { instance.get_physical_device_queue_family_properties(physical) }",
         """let (p2_pci,p2_uuid,p2_luid) = p2_identity(&instance,physical)?;
        let id_text: String = p2_uuid.iter().map(|b|format!("{b:02x}")).collect();
        let luid_text = p2_luid.map(|l|format!("{l:016x}")).unwrap_or_default();
        eprintln!("[p2-device] worker={p2_worker} pci={p2_pci} uuid={id_text} luid={luid_text} family={queue_family} mirror={p2_mirror}");
        let timestamp_bits = unsafe { instance.get_physical_device_queue_family_properties(physical) }"""),
        ("let apart = (evenly && fg_picked.is_none()",
         "let apart = (!p2_worker && evenly && fg_picked.is_none()"),
        ("pub fn remake_surface(&mut self) -> Result<()> {", """pub fn remake_surface(&mut self) -> Result<()> {
        if self.p2_worker {return Err("P2 worker attempted to remake surface".into());}"""),
        ("        Ok(Gpu {", """        Ok(Gpu {
            p2_mirror,p2_worker,p2_pci,p2_uuid,p2_luid,"""),
        ("let fsr_queues = fsr.zip(self.fg_queues);",
         """if self.p2_worker { return Ok(None); }
        let fsr_queues = fsr.zip(self.fg_queues);"""),
    ], "mirror_gpu.rs")
    new_renderer = transformed(renderer, [
        ("pub struct Renderer {", """pub struct Renderer {
    p2_child: Option<Box<Renderer>>,
    p2_seen: bool,
    p2_again: bool,
    p2_recorded: bool,
    p2_resources: u64,
    p2_draws: u64,
    p2_traces: u64,"""),
        ("    pub fn new(\n        window: crate::gpu::NativeWindow,",
         "    fn p2_device(\n        window: crate::gpu::NativeWindow,"),
        ("        host: Option<&dyn crate::gpu::VulkanHost>,",
         """        host: Option<&dyn crate::gpu::VulkanHost>,
        p2_mirror: bool,
        p2_worker: bool,"""),
        ("and_then(upscale::Backend::needs), framegen.is_some())?;",
         "and_then(upscale::Backend::needs), framegen.is_some(), p2_mirror, p2_worker)?;"),
        ("        let mut renderer = Renderer {", """        let mut renderer = Renderer {
            p2_child:None,p2_seen:false,p2_again:false,p2_recorded:false,
            p2_resources:0,p2_draws:0,p2_traces:0,"""),
        ("    pub fn render_blended(&mut self, frame:", "    fn p2_draw(&mut self, frame:"),
        ("if self.recreate && game && self.no_display", "if !self.gpu.p2_worker && self.recreate && game && self.no_display"),
        ("match if shrink { None } else { self.ahead.take(bytes) }",
         "match if shrink || self.gpu.p2_worker { None } else { self.ahead.take(bytes) }"),
        ("let mut mark = |at: &'static str, when: Option<Instant>| {", """let p2_log = self.gpu.p2_mirror && self.p2_draws < 6;
        let p2_worker = self.gpu.p2_worker;
        if p2_log { eprintln!("[p2-stage] worker={p2_worker} frame={} slot={f} phase=begin",frame.number); }
        let mut mark = |at: &'static str, when: Option<Instant>| {
            if p2_log {eprintln!("[p2-stage] worker={p2_worker} frame={} slot={f} phase={at}",frame.number);}"""),
        ("let queued = self.gpu.present(sc, index, &info, self.apart);", """if p2_log {eprintln!("[p2-present] enter image={index}");}
            let queued = self.gpu.present(sc, index, &info, self.apart);
            if p2_log {eprintln!("[p2-present] return {queued:?}");}"""),
        ("self.lit_again = may && !due;",
         "self.lit_again = if self.gpu.p2_worker {self.p2_again} else {may && !due};"),
        ("let shot = if matches!(pass, Pass::Game) && first_time",
         "let shot = if !self.gpu.p2_worker && matches!(pass, Pass::Game) && first_time"),
        ("if game && show && !self.unseen && first_shown.is_some() {",
         "if !self.gpu.p2_worker && game && show && !self.unseen && first_shown.is_some() {"),
        ("self.upload_geometry(frame, f, textures)?;", """self.upload_geometry(frame, f, textures)?;
            if game && self.gpu.p2_mirror { self.p2_resources=p2_resource_batch(self.p2_resources,frame); }"""),
        ("let traced = if game { self.trace_frame(cmd, f, frame, blocks, blended, motion_before.as_deref(), (show || dump_this) && !between && !lit_again) } else { Vec::new() };",
         """if !self.gpu.p2_worker {self.p2_seen = (show || dump_this) && !between && !lit_again;}
        let traced = if game { self.trace_frame(cmd, f, frame, blocks, blended, motion_before.as_deref(), self.p2_seen) } else { Vec::new() };"""),
        ("if !read_back.is_empty() {", "if !self.gpu.p2_worker && !read_back.is_empty() {"),
        ("answers.give(number, &found);", "if !self.gpu.p2_worker {answers.give(number, &found);}"),
        ("                        self.trace_cut = false;", """                        self.p2_recorded = true;
                        self.trace_cut = false;"""),
        ("let scene = trace::Scene {", """let scene = trace::Scene {
            p2_game_frame: frame.number,
            p2_resources: self.p2_resources,"""),
        ("let _ = self.gpu.wait_idle();\n        sb4_perf::closing(\"the graphics card is idle\");", """
        if let Some(worker) = self.p2_child.as_mut() {
            worker.settle_for_exit(leaving);
            eprintln!("[p2-mirror] complete draws={} traces={}",self.p2_draws,self.p2_traces);
        }
        match self.gpu.wait_idle() {
            Ok(()) => if let Some(t) = self.tracer.as_mut() { t.p2_flush(&self.gpu); },
            Err(e) => eprintln!("[p2-error] idle failed worker={} {e:?}",self.gpu.p2_worker),
        }
        sb4_perf::closing("the graphics card is idle");"""),
    ], "mirror_renderer.rs")
    gpu.write_text(new_gpu, encoding="utf-8", newline="\n")
    renderer.write_text(new_renderer, encoding="utf-8", newline="\n")
