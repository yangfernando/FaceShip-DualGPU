"""Split direct-light ownership in the P5-derived renderer without altering its source."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(source, anchor, value):
    if source.count(anchor) != 1:
        raise ValueError(f"Unexpected P6.2 anchor: {anchor[:96]!r}")
    return source.replace(anchor, value)


def template(name):
    return (HERE / name).read_text(encoding="utf-8").rstrip()


def shader(source):
    # Paths is used for control bits only in the first-hit pipelines; the
    # original 128-byte push block is restored before dispatching any bounce.
    before, begin, rest = source.partition("fn cs_direct(")
    primary, end, after = rest.partition("// The layer seen through (see")
    layer, worker_begin, worker = after.partition("fn cs_worker_direct(")
    if not begin or not end or not worker_begin or "let hit = met[p.y * trace.width + p.x];" not in layer:
        raise ValueError("P6.2 expected direct, layer, bounce and worker entries")
    layer_only = layer.split("fn cs_bounce(",1)[0]
    if "first.around" in layer_only or "m.around" in layer_only:
        raise ValueError("P6.2 layer reads remote around")
    anchor = "    let dir = camera_ray(id.xy);"
    primary = once(primary, anchor, """    let p62_remote = (trace.paths & 256u) != 0u &&
        id.y >= (trace.corners & 65535u) && id.y < (trace.corners >> 16u);
    let p62_count = (trace.paths & 512u) != 0u;
""" + anchor)
    anchor = "        textureStore(out_direct, id.xy, vec4<f32>(0.0));"
    primary = once(primary, anchor, """        if (!p62_remote) {
            textureStore(out_direct, id.xy, vec4<f32>(0.0));
            if (p62_count) { atomicAdd(&layer_work[7], 1u); }
        }""")
    anchor = "    textureStore(out_motion, id.xy, motion);"
    primary = once(primary, anchor, anchor + "\n" + template("direct_skip.wgsl"))
    anchor = "    textureStore(out_direct, id.xy, vec4<f32>(direct, 1.0));"
    primary = once(primary, anchor, """    if (!p62_remote) {
        textureStore(out_direct, id.xy, vec4<f32>(direct, 1.0));
        if (p62_count) { atomicAdd(&layer_work[7], 1u); }
    }""")
    anchor = "    let sparse = (trace.paths & 1u) != 0u;"
    worker = once(worker, anchor, anchor + """
    let p62_direct = (trace.paths & 256u) != 0u && !sparse;
    let p62_count = (trace.paths & 512u) != 0u;""")
    anchor = "        if (!sparse) { met[at].record = NO_RECORD; }"
    worker = once(worker, anchor, anchor + """
        if (p62_direct) {
            textureStore(out_direct, id.xy, vec4<f32>(0.0));
            if (p62_count) { atomicAdd(&layer_work[7], 1u); }
        }""")
    worker = once(worker, "    if (!statistic || (skip & 2048u)",
                  "    if ((!statistic && !p62_direct) || (skip & 2048u)")
    anchor = "    let here = shares(s, -dir, hit.record);"
    worker = once(worker, anchor, anchor + """
    if (p62_count) {
        atomicAdd(&layer_work[5], 1u);
        if (sparse) { atomicAdd(&layer_work[6], 1u); }
    }
    if (p62_direct) {
        let direct = mix(here.direct, max(vec3<f32>(1.0) - here.around, here.direct), emit);
        textureStore(out_direct, id.xy, vec4<f32>(direct, 1.0));
        if (p62_count) { atomicAdd(&layer_work[7], 1u); }
    }""")
    return before + begin + primary + end + layer + worker_begin + worker


def tracer(text):
    text = once(text, "light && matches!(index, 1 | 2)",
                "light && (matches!(index, 1 | 2) || index == 0 && crate::renderer::p62_requested())")
    anchor = 'for (name, image) in [("around", &targets.around), ("specular", &targets.specular)] {'
    text = once(text, anchor, """for (name, image) in [("around", &targets.around), ("specular", &targets.specular), ("direct", &targets.direct)] {
                    if name == "direct" && !crate::renderer::p62_requested() { continue; }""")
    text = once(text, "let usage = if local_worker(gpu) { usage | vk::BufferUsageFlags::TRANSFER_DST }",
                "let usage = if local_worker(gpu) || crate::renderer::p62_requested() { usage | vk::BufferUsageFlags::TRANSFER_DST }")
    anchor = "            let local = p3_worker && local_worker(gpu);"
    text = once(text, anchor, anchor + """
            let p62_active = p3_active && p62_enabled();
            if p62_active && (!crate::renderer::p62_requested() || (p3_worker && !local)
                || options.rate != 1 || options.guides || options.debug != 0 || !options.denoise) {
                return Err("P6.2 requires local worker, rate 1 and native denoising".into());
            }
            let p62_audit = p62_active && p2_selected(scene.p2_game_frame)?;
            let p62_flags = (u32::from(p62_active) << 8) | (u32::from(p62_audit) << 9);
            let (p62_lo, p62_hi) = if p62_active {
                let flip = crate::p3_bridge::reverse();
                let (lo,hi) = p62_bounds(rows,p2_percent,flip)?;
                let (start,end) = if p3_worker { (lo,hi) } else if flip { (hi,rows) } else { (0,lo) };
                let transferred = u64::from(hi-lo) * u64::from(extent.width);
                eprintln!("[p62-work] worker={} trace_frame={} game_frame={} lo={start} hi={end} width={} rows={rows} direct_pixels={} transferred={transferred} bytes={} audit={}",
                    p3_worker as u8,self.frame,scene.p2_game_frame,extent.width,
                    u64::from(end-start)*u64::from(extent.width),transferred*24,p62_audit as u8);
                (lo,hi)
            } else { (0,0) };""")
    text = once(text, "if local {0} else {full},u8::from(!local",
                "if p62_active { r.exports } else if local {0} else {full},u8::from(!local")
    text = once(text, "r.exports,u64::from(r.exports)*16);",
                "r.exports,u64::from(r.exports)*if p62_active {24} else {16});")
    text = once(text, "let host = gpu.create_host_buffer(48,vk::BufferUsageFlags::TRANSFER_DST)?;",
                """let mut host = gpu.create_host_buffer(if p62_audit {64} else {48},vk::BufferUsageFlags::TRANSFER_DST)?;
                // The worker writes counters at 32..48. The primary has none;
                // define that padding on the CPU before either GPU copy.
                if p62_audit && !p3_worker { host.write(32,&[0u8;16]); }""")
    text = once(text, "rows:local_geometry.filter(|_|local),", "rows:local_geometry.filter(|_|local), p62_audit,")
    anchor = "                if n == 0 && local {"
    text = once(text, anchor, template("direct_pass.rs") + "\n" + anchor)
    text = once(text, "let mode = sparse | (u32::from(local_audit) << 1);",
                "let mode = sparse | (u32::from(local_audit) << 1) | p62_flags;")
    text = once(text, "let planes = [targets.around.image, targets.specular.image];",
                "let planes = [targets.around.image, targets.specular.image, targets.direct.image];")
    text = once(text, "                        if full {\n                            // Reference uses",
                "                        if full && !p62_active {\n                            // Reference uses")
    text = once(text, "                            for image in planes {",
                "                            for image in [planes[0],planes[1]] {")
    anchor = "                        clock.mark(d, p3_cmd, f, 2);"
    text = once(text, anchor, anchor + """
                        if p62_active && full {
                            // P62_MERGED_DIRECT
                        }""")
    text = once(text, "struct LocalAudit {", "struct LocalAudit {\n    p62_audit: bool,")
    anchor = "            if self.rows.is_some() {\n                d.cmd_copy_buffer(cmd,met,self.host.buffer,"
    text = once(text, anchor, """            if self.p62_audit {
                d.cmd_copy_buffer(cmd, met, self.host.buffer,
                    &[vk::BufferCopy {src_offset:at+16,dst_offset:48,size:16}]);
            }
""" + anchor)
    text = once(text, """        let mut words = [0u32;12];
        let len = if item.rows.is_some() {48} else {32};""", """        let mut words = [0u32;16];
        let len = if item.p62_audit {64} else if item.rows.is_some() {48} else {32};""")
    anchor = '        if !valid {return Err("short local worker counters".into());}'
    text = once(text, anchor, anchor + """
        if item.p62_audit {
            if item.rows.is_none() {words[8..12].fill(0);}
            eprintln!("[p62-count] worker={} trace_frame={} game_frame={} skipped={} evaluated={} retained={} written={}",
                gpu.p2_worker as u8,item.trace,item.game,words[12],words[13],words[14],words[15]);
        }""")
    return text + "\n" + template("direct.rs") + "\n"


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    if (tree / ".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock","upstream","build/p0","build/p2","build/p3","build/p4","build/p4-scan","build/p41","build/p4next","build/p5")):
        raise ValueError("P6.2 needs an isolated source tree")
    changes = {}
    for name, transform in [("src/trace.rs", tracer), ("shaders/pathtrace.wgsl", shader)]:
        file = tree / "crates/render" / name
        if not file.resolve().is_relative_to(tree):
            raise ValueError("P6.2 source outside tree")
        changes[file] = transform(file.read_text(encoding="utf-8"))
    for file, text in changes.items():
        file.write_text(text, encoding="utf-8", newline="\n")
