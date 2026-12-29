"""Worker-local primary hits and conservative offscreen raster pruning after P4.1."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"Local worker anchor changed: {key[:90]!r}")
    return text.replace(key, value)


def template(name):
    return (HERE / name).read_text(encoding="utf-8").rstrip()


def shader(text):
    # Keep the original cs_direct and its entry-point ABI intact. Reuse its
    # exact ray mask, hit packing and per-probe sky/occlusion decision code.
    direct = text.split("fn cs_direct(", 1)[1].split("// The layer seen through (see", 1)[0]
    shoot = direct[direct.index("    let dir = camera_ray(id.xy);"):direct.index("    let guides = ")]
    hit = direct[direct.index("    let around = vec3<u32>"):direct.index("    // (One pixel in 64:")]
    stats = direct[direct.index("    // (One pixel in 64:"):direct.index("    // (In the open the lights' part")]
    if any(stats.count(f"atomicAdd(&openness.{field},") != 1 for field in ("seen", "lit", "sky", "rays")):
        raise ValueError("Upstream openness sampling changed")
    extra = template("local.wgsl")
    for key, block in [("SHOOT", shoot), ("HIT", hit), ("STATISTICS", stats)]:
        extra = once(extra, "// LOCAL_" + key, block.strip())
    return text + "\n" + extra + "\n"


def tracer(text):
    text = once(text, "    with_guides: bool,\n) -> Result<Vec<vk::Pipeline>>",
                "    with_guides: bool,\n    local: bool,\n) -> Result<Vec<vk::Pipeline>>")
    text = once(text, '        (shader, c"cs_direct", layout, true),',
                '        if local { (shader, c"cs_worker_direct", layout, false) } else { (shader, c"cs_direct", layout, true) },')
    text = once(text, "        let with_guides = gpu.nvidia;", """        let local = local_worker(gpu);
        let with_guides = gpu.nvidia && !local;""")
    text = once(text, "compile(&device, cache, layout, denoise_layout, info, with_guides)",
                "compile(&device, cache, layout, denoise_layout, info, with_guides, local)")
    text = once(text, "            with_guides: gpu.nvidia,", "            with_guides,")
    text = once(text, "pub struct Tracer {", """pub struct Tracer {
    local_audits: [Option<LocalAudit>; FRAMES_IN_FLIGHT],""")
    text = once(text, "        Ok(Tracer {", """        Ok(Tracer {
            local_audits: std::array::from_fn(|_| None),""")
    text = once(text, "        self.p2_retire(gpu, f)?;", """        self.p2_retire(gpu, f)?;
        self.local_retire(gpu, f)?;""")
    text = once(text, "        let met = match Buffer::new(gpu, layer_at + layer_bytes, usage) {",
                """        let usage = if local_worker(gpu) { usage | vk::BufferUsageFlags::TRANSFER_DST } else { usage };
        let met = match Buffer::new(gpu, layer_at + layer_bytes, usage) {""")
    key = "            let [mut direct, bounce, layer, pick, fix] = pipelines;"
    text = once(text, key, template("local_dispatch.rs") + "\n" + key)
    key = "                if n != 1 || scene.parts[SEE_THROUGH] > 0 {"
    text = once(text, key, template("local_pass.rs") + "\n" + key)
    key = "                            p3_validate_bands(height, split, flip, &bands)?;"
    text = once(text, key, key + """
                        if local_geometry.is_some_and(|r| (r.lo,r.hi)!=(worker_lo,worker_hi)) {
                            return Err("local direct and bounce coverage differ".into());
                        }""")
    key = "        self.copy_layer(gpu, cmd, met_buffer, layer_at, extent.width * rows);"
    text = once(text, key, "        if !local_worker(gpu) { self.copy_layer(gpu, cmd, met_buffer, layer_at, extent.width * rows); }")
    key = "            if let Err(e) = self.p2_retire(gpu, slot) {"
    text = once(text, key, """            if let Err(e) = self.local_retire(gpu, slot) { eprintln!("[local-error] {e}"); }
""" + key)
    text = once(text, "        let t = self.p4.as_mut().ok_or(\"P4 no trace before mode boundary\")?;",
                """        for f in 0..FRAMES_IN_FLIGHT { self.local_retire(gpu, f)?; }
        let t = self.p4.as_mut().ok_or("P4 no trace before mode boundary")?;""")
    key = "            if let Some(mut t) = self.p4.take() {"
    text = once(text, key, """            for mut a in self.local_audits.iter_mut().filter_map(Option::take) {
                gpu.destroy_host_buffer(&mut a.host);
            }
""" + key)
    return text + "\n" + template("local.rs") + "\n"


def raster(text):
    key = "        let first_time = frame.number != prepared || frame.number == 0;"
    text = once(text, key, key + "\n        let local_worker = game && trace::local_worker(&self.gpu);")
    text = once(text, "if first_time && game {", "if first_time && game && !local_worker {")
    text = once(text, "if first_time && game && frame.peek_answers.is_some()",
                "if first_time && game && !local_worker && frame.peek_answers.is_some()")
    text = once(text, "if game && frame.peek_answers.is_some() { &frame.peeks }",
                "if game && !local_worker && frame.peek_answers.is_some() { &frame.peeks }")
    key = "        for (i, command) in frame.commands.iter().enumerate().skip(from) {"
    text = once(text, key, """        let dead = if local_worker && !self.motion_on &&
            !self.eye_pass && !self.vr_screen && self.ui_target.is_none() && self.color == Color::Eight &&
            split.is_none() && !again && hud.iter().all(|&kind| kind == 0) {
            local_dead_draws(frame,self.efb_scale,self.efb_extent())
        } else { Vec::new() };
        let mut local_omitted = 0u32;
""" + key)
    key = """                Command::Draw(draw) => {
                    // The interface is drawn over the upscaled picture, where there is one."""
    text = once(text, key, """                Command::Draw(draw) => {
                    if dead.get(i).copied().unwrap_or(false) {
                        local_omitted += 1;
                        continue;
                    }
                    // The interface is drawn over the upscaled picture, where there is one.""")
    key = "        if !peeks.is_empty() {\n            if !open {"
    text = once(text, key, """        if local_worker {
            let copies = frame.commands.iter().filter(|c| matches!(c,Command::CopyToTexture(_))).count();
            let reads = if first_time {frame.commands.iter().filter(|c| matches!(c,Command::ReadCopy(_))).count()} else {0};
            let skipped_peeks = if first_time && frame.peek_answers.is_some() {frame.peeks.len()} else {0};
            eprintln!("[p4-raster] game_frame={} omitted={local_omitted} copies={copies} reads_skipped={reads} peeks_skipped={skipped_peeks}",frame.number);
        }
""" + key)
    return text + "\n" + template("local_raster.rs") + "\n"


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    if (tree / ".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan", "build/p41")):
        raise ValueError("Local worker patch needs an independent source archive")
    changes = {}
    for name, transform in [("src/trace.rs", tracer), ("src/renderer.rs", raster),
                             ("shaders/pathtrace.wgsl", shader)]:
        file = tree / "crates/render" / name
        if not file.resolve().is_relative_to(tree):
            raise ValueError("Local worker source outside copy")
        changes[file] = transform(file.read_text(encoding="utf-8"))
    for file, data in changes.items():
        file.write_text(data, encoding="utf-8", newline="\n")
