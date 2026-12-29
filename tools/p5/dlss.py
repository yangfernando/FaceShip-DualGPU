"""Layer primary-only DLSS SR/RR on the disposable P4 Next source tree."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P5 DLSS anchor changed: {key[:100]!r}")
    return text.replace(key, value)


def upscale(text):
    # Capture actual kit success. A stretched result also has an output image,
    # so neither an image nor successful context creation is sufficient proof.
    text = once(text, "pub(crate) struct Upscale {", """pub(crate) struct Upscale {
    pub(crate) p5_evaluated: Option<bool>,""")
    text = once(text, "    kit_input: vk::Extent2D,", "    pub(crate) kit_input: vk::Extent2D,")
    text = once(text, "            kit_input: vk::Extent2D::default(),", """            kit_input: vk::Extent2D::default(),
            p5_evaluated: None,""")
    anchor = "        let ran = if ready { self.run_kit(gpu, cmd, &given, output, job, shown) } else { Err(String::new()) };"
    return once(text, anchor, anchor + """
        if ran.is_ok() && matches!(self.backend, Backend::Dlss(_)) {
            self.p5_evaluated = Some(self.denoising);
        }""")


def renderer(text):
    # The existing P3 single-device and offscreen constructors share the same
    # build. Permit only the upscaler combination explicitly supported here.
    text = once(text, "pub struct Renderer {", """pub struct Renderer {
    p5_inputs: Option<P5TraceInputs>,""")
    text = once(text, "        let mut renderer = Renderer {", """        let mut renderer = Renderer {
            p5_inputs: None,""")
    text = once(text, """        if host.is_some() || !settings.path_tracing.on || settings.hdr
            || settings.upscaler != sb4_settings::Upscaler::Off
            || settings.frame_generation != sb4_settings::FrameGeneration::Off {
            return Err("P2 mirror needs a non-VR SDR path-traced run without upscaling or frame generation".into());
        }""", """        let dlss = settings.upscaler == sb4_settings::Upscaler::Dlss;
        if host.is_some() || !settings.path_tracing.on || settings.hdr
            || (settings.upscaler != sb4_settings::Upscaler::Off && !(dlss && crate::p3_bridge::enabled()))
            || (settings.frame_generation != sb4_settings::FrameGeneration::Off &&
                !(dlss && settings.frame_generation == sb4_settings::FrameGeneration::Dlss)) {
            return Err("P5 needs SDR path tracing, with optional primary DLSS and DLSS-G".into());
        }""")
    text = once(text, "        local.reflex = sb4_settings::Reflex::Off;", """        local.reflex = sb4_settings::Reflex::Off;
        local.upscaler = sb4_settings::Upscaler::Off;
        local.frame_generation = sb4_settings::FrameGeneration::Off;
        local.kits = None;
        local.path_tracing.ray_reconstruction = false;
        if dlss {
            local.msaa = 1;
            local.lines = None;
            local.scale = 1.0 / upscale_ratio(&settings).max(1.0);
        }""")
    text = once(text, """        p2_worker: bool,
    ) -> Result<Renderer> {""", """        p2_worker: bool,
        p5_rounded: bool,
    ) -> Result<Renderer> {""")
    text = once(text, "overlay,host,false,false);", "overlay,host,false,false,false);")
    text = once(text, "local,quiet,None,true,true)?);", "local,quiet,None,true,true,dlss)?);")
    text = once(text, "settings,overlay,None,true,false)?;", """settings,overlay,None,true,false,false)?;
        master.p5_align_worker(&mut worker)?;""")
    text = once(text, "let backend = if host.is_some() { None } else { upscale::Backend::find(",
                "let backend = if p2_worker || host.is_some() { None } else { upscale::Backend::find(")
    text = once(text, "        let whole = upscale.is_some();",
                "        let whole = upscale.is_some() || (p2_worker && p5_rounded);")
    text = once(text, """        renderer.make_ahead();
        Ok(renderer)""", """        let active = renderer.upscale.as_ref().is_some_and(|u|matches!(u.backend,upscale::Backend::Dlss(_)));
        let rr = renderer.upscale.as_ref().is_some_and(Upscale::denoises);
        eprintln!("[p5-kit] worker={} pci={} requested={} backend={} rr_supported={}",
            renderer.gpu.p2_worker as u8,renderer.gpu.p2_pci,p5_requested(&renderer.settings),
            if active {"dlss"} else {"off"},rr as u8);
        renderer.make_ahead();
        Ok(renderer)""")
    text = once(text, "            if scene.is_some() || keeping.is_some() || cmd != whole || self.upscale.is_some() {",
                """            if scene.is_some() || keeping.is_some() || cmd != whole ||
                self.upscale.as_ref().is_some_and(|u| !matches!(u.backend,upscale::Backend::Dlss(_))) {""")
    # Switches between RR and the built-in denoiser must affect the worker's
    # bounce density too, even though no guides or DLSS calls belong there.
    text = once(text, """        let extent = self.efb_extent();
        let worker = self.p2_child.as_mut().ok_or("P3 missing worker")?;
        if worker.efb_extent() != extent || worker.settings.path_tracing != self.settings.path_tracing""",
                """        let extent = self.efb_extent();
        let inputs = self.upscale.as_ref().map(|_| P5TraceInputs {
            sampling: self.upscale_now, reconstruct: self.reconstructs(),
        });
        let mut worker = self.p2_child.take().ok_or("P3 missing worker")?;
        let aligned = self.p5_align_worker(&mut worker);
        self.p2_child = Some(worker);
        aligned?;
        let worker = self.p2_child.as_mut().ok_or("P3 missing worker")?;
        worker.p5_inputs = inputs;
        let mut expected = self.settings.path_tracing;
        expected.ray_reconstruction = false;
        if worker.efb_extent() != extent || worker.settings.path_tracing != expected""")
    text = once(text, "    fn refresh_upscale_now(&mut self) {", """    fn refresh_upscale_now(&mut self) {
        if let Some(inputs) = self.p5_inputs {
            self.upscale_now = inputs.sampling;
            return;
        }""")
    text = once(text, "        let jitter = if self.motion_on { self.upscale_now.jitter } else { [0.0; 2] };",
                "        let jitter = if self.motion_on || self.p5_inputs.is_some() { self.upscale_now.jitter } else { [0.0; 2] };")
    text = once(text, """        let reconstruct = self.reconstructs();
        let traced = self.trace_scene""", """        self.p2_recorded = false;
        let reconstruct = self.p5_inputs.map_or_else(||self.reconstructs(), |p|p.reconstruct);
        let traced = self.trace_scene""")
    text = once(text, "        if reconstruct && !self.traced_for_reconstruction",
                "        if !self.gpu.p2_worker && reconstruct && !self.traced_for_reconstruction")
    text = once(text, "                    guides: reconstruct,", "                    guides: reconstruct && !self.gpu.p2_worker,")
    text = once(text, "                    between: std::mem::take(&mut self.light_drawn_again) && reconstruct,",
                "                    between: std::mem::take(&mut self.light_drawn_again) && reconstruct && !self.gpu.p2_worker,")
    text = once(text, "                        self.traced_for_reconstruction = reconstruct;",
                "                        self.traced_for_reconstruction = reconstruct && !self.gpu.p2_worker;")
    # Record the kit's actual work and distinguish neutral-guide frames, failed
    # evaluations, and intermediate pictures which reuse a previously made output.
    anchor = "        let wants_denoise = self.settings.path_tracing.ray_reconstruction && self.tracing_wanted();"
    text = once(text, anchor, """        if self.gpu.p2_worker { return Err("P5 upscaling attempted on the worker".into()); }
        let p5_request = p5_requested(&self.settings);
        let p5_game = self.drawing;
        let p5_traced = self.p2_recorded && self.traced_views.is_some();
        let p5_pci = &self.gpu.p2_pci;
        let p5_log = |actual:&str, input:vk::Extent2D, guides:bool, reset:bool| {
            if p5_request != "off" {
                eprintln!("[p5-dlss] worker=0 pci={p5_pci} game_frame={p5_game} requested={p5_request} actual={actual} input_width={} input_height={} output_width={} output_height={} guides={} reset={} traced={}",
                    input.width,input.height,output.width,output.height,guides as u8,reset as u8,p5_traced as u8);
            }
        };
""" + anchor)
    text = once(text, """        if let Err(e) = fitted {
            // Shown as it is drawn this time.""", """        if let Err(e) = fitted {
            p5_log("fallback",src.extent,false,true);
            // Shown as it is drawn this time.""")
    anchor = "        upscale.record(&self.gpu, cmd, drawn, depth, motion, &job, &mut then);"
    text = once(text, anchor, """        upscale.p5_evaluated = None;
""" + anchor + """
        let actual = match upscale.p5_evaluated { Some(true) => "rr", Some(false) => "sr", None => "fallback" };
        p5_log(actual,upscale.kit_input,actual == "rr" && job.guides.is_some(),job.reset);""")
    return text + "\n" + (HERE / "dlss.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree / ".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan", "build/p41", "build/p4next")):
        raise ValueError("P5 requires an independent source archive")
    src = tree / "crates/render/src"
    changes = {}
    for name, transform in [("renderer.rs", renderer), ("upscale.rs", upscale)]:
        file = src / name
        if not file.resolve().is_relative_to(tree):
            raise ValueError("P5 DLSS source outside tree")
        changes[file] = transform(file.read_text(encoding="utf-8"))
    for file, text in changes.items():
        file.write_text(text, encoding="utf-8", newline="\n")
