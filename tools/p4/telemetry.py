"""Layer P4 timing, controlled per-block seeds and sparse output checks onto P3."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P4 telemetry anchor not unique: {key!r}")
    return text.replace(key, value)


def instrument(text):
    # An allocated split timer can outlive its mode. Do not select a dispatch
    # from its mere presence when the same tracer later draws a single full pass.
    text = once(text, "if let Some(p2_timer) = self.p2_split_timer.as_mut() {",
                """if p2_percent != 0 {
                            let p2_timer = self.p2_split_timer.as_mut().ok_or("P4 split clock missing")?;""")
    text = once(text, "if !p3_worker && self.p2_split_timer.is_some() && p2_selected(",
                "if !p3_worker && p2_percent != 0 && p2_selected(")
    text = once(text, "pub struct Scene {", """pub struct Scene {
    pub p4_source: Option<(u64, u32)>,""")
    text = once(text, "pub struct Tracer {", """pub struct Tracer {
    p4: Option<P4Telemetry>,""")
    text = once(text, "        Ok(Tracer {", """        Ok(Tracer {
            p4: None,""")
    text = once(text, "        self.p2_retire(gpu, f)?;", """        self.p2_retire(gpu, f)?;
        if let Some(t) = self.p4.as_mut() { t.retire(gpu, f)?; }
        let p4_index = crate::renderer::p4_index();
        if let Some((_, draw)) = p4_index {
            if self.p4.is_none() {
                if std::env::var_os("SB4_P2_FRAMES").is_some() || !options.denoise || options.guides || options.between {
                    return Err("P4 needs independent native denoising with P2 captures disabled".into());
                }
                self.p4 = Some(P4Telemetry::new(gpu)?);
            }
            if draw == 0 {
                self.forget();
                self.jitter_before = [0.0; 2];
                // cs_sky reads the previous counts even when known is reset.
                // Complete old shader accesses before clearing all 32 bytes.
                let free = vk::MemoryBarrier2::default()
                    .src_stage_mask(vk::PipelineStageFlags2::ALL_COMMANDS)
                    .src_access_mask(vk::AccessFlags2::MEMORY_WRITE | vk::AccessFlags2::MEMORY_READ)
                    .dst_stage_mask(vk::PipelineStageFlags2::ALL_TRANSFER)
                    .dst_access_mask(vk::AccessFlags2::TRANSFER_WRITE);
                unsafe { gpu.device.cmd_pipeline_barrier2(cmd, &vk::DependencyInfo::default().memory_barriers(&[free])) };
                self.openness_fresh = true;
            }
        }""")
    text = once(text, "        let constants = Constants {", """        let p4_seed = match p4_index {
            Some((_, draw)) => p4_sample(draw)?,
            None => self.frame as u32,
        };
        let constants = Constants {""")
    text = once(text, "            frame: self.frame as u32,", "            frame: p4_seed,")
    text = once(text, "PHASES[(self.frame % 4) as usize]", "PHASES[(p4_seed % 4) as usize]")
    text = once(text, "        let mut p3_cmd = cmd;", """        if let Some(index) = p4_index {
            self.p4.as_mut().unwrap().start(gpu, cmd, f, index, self.frame, scene, records, &constants)?;
        }
        let mut p3_cmd = cmd;""")
    text = once(text, "                    if n == 2 && p3_active {", """                    if n == 2 && p4_index.is_some() {
                        self.p4.as_ref().unwrap().mark(gpu, cmd, f, 1);
                    }
                    if n == 2 && p3_active {""")
    text = once(text, "        self.copy_emits(gpu, cmd, scene);", """        if p4_index.is_some() {
            let t = self.p4.as_ref().unwrap();
            t.mark(gpu, cmd, f, 2);
            if let Some(cap) = t.capture.as_ref().filter(|cap| cap.slot == f) {
                cap.copy(gpu, cmd, targets);
            }
        }
        self.copy_emits(gpu, cmd, scene);""")
    text = once(text, "        self.last = !p3_worker && (options.denoise || self.between);", """        self.last = !p3_worker && (options.denoise || self.between);
        if p4_index.is_some() {
            self.p4.as_ref().unwrap().mark(gpu, cmd, f, 3);
        }""")
    text = once(text, "        let base = DenoiseConstants {", """        if let Some((block, draw)) = crate::renderer::p4_index() {
            if !denoise || history.is_none() || between || !scene.continued ||
               (flags & 1 != 0) != (draw == 0) || self.last != (draw != 0) {
                return Err(format!("P4 denoiser history mismatch block={block} draw={draw} flags={flags}"));
            }
        }
        let base = DenoiseConstants {""")
    text = once(text, "        self.p2_drain_timestamps(gpu);", """        self.p2_drain_timestamps(gpu);
        if let Some(t) = self.p4.as_mut() {
            for f in 0..FRAMES_IN_FLIGHT {
                if let Err(e) = t.retire(gpu, f) {
                    eprintln!("[p4-error] {e}");
                }
            }
        }""")
    text = once(text, "            if let Some(mut t) = self.p2_split_timer.take() {", """            if let Some(mut t) = self.p4.take() {
                if let Some(mut cap) = t.capture.take() { gpu.destroy_host_buffer(&mut cap.buffer); }
                d.destroy_query_pool(t.pool, None);
            }
            if let Some(mut t) = self.p2_split_timer.take() {""")
    return text + "\n" + (HERE / "telemetry.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree / ".git").exists() or tree in (root / "build/p2/src", root / "build/p3/src"):
        raise ValueError("P4 telemetry requires an isolated source archive")
    src = tree / "crates/render/src"
    trace, renderer, bridge, timer = (src / name for name in
                                    ("trace.rs", "renderer.rs", "p3_bridge.rs", "p2_split_timer.rs"))
    if any(not f.resolve().is_relative_to(tree) for f in (trace, renderer, bridge, timer)):
        raise ValueError("P4 telemetry source outside archive")
    output = instrument(trace.read_text(encoding="utf-8"))
    draw = once(renderer.read_text(encoding="utf-8"), "        let scene = trace::Scene {", """        let scene = trace::Scene {
            // Snapshot immutable input arrays at each block boundary. Per-draw
            // trace records and all camera parameters are signed independently.
            p4_source: p4_index().filter(|&(_, i)| i == 0).map(|_| {
                use std::hash::{Hash, Hasher};
                let mut h = std::collections::hash_map::DefaultHasher::new();
                (frame.number, frame.picture, frame.commands.len()).hash(&mut h);
                frame.vertices.hash(&mut h);
                frame.indices.hash(&mut h);
                frame.consts.hash(&mut h);
                let mut count = 0u32;
                for (i, cmd) in frame.commands.iter().enumerate() {
                    if let Command::Draw(d) = cmd {
                        (i, d.source, d.topology, d.first_index, d.index_count, d.geometry,
                         d.blocks, d.state, d.textures, d.six_bits).hash(&mut h);
                        count += 1;
                    }
                }
                (h.finish(), count)
            }),""")
    key = once(bridge.read_text(encoding="utf-8"), "[0, 3, 1, 2][(self.trace % 4) as usize]",
               """{
                    let seed = match crate::renderer::p4_index() {
                        Some((_, draw)) => crate::trace::p4_sample(draw)?,
                        None => self.trace as u32,
                    };
                    [0, 3, 1, 2][(seed % 4) as usize]
                }""")
    key = once(key, '    *ON.get_or_init(|| std::env::var("SB4_P3").as_deref() == Ok("1"))',
               """    // The device pair remains allocated while single-device controls run.
    let active = *ON.get_or_init(|| std::env::var("SB4_P3").as_deref() == Ok("1"));
    active && crate::renderer::p4_mode().is_none_or(|mode| mode == 2)""")
    timing = once(timer.read_text(encoding="utf-8"), "fn p2_percentage() -> Result<u32> {",
                  """fn p2_percentage() -> Result<u32> {
    if crate::renderer::p4_mode() == Some(0) { return Ok(0); }""")
    for path, data in [(trace, output), (renderer, draw), (bridge, key), (timer, timing)]:
        path.write_text(data, encoding="utf-8", newline="\n")
