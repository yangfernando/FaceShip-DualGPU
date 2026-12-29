"""Split the worker graphics command just before its first bounce band."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P6.3 expected one trace anchor: {key[:90]!r}")
    return text.replace(key, value)


def instrument(text):
    anchor = "            let p62_active = p3_active && p62_enabled();"
    text = once(text, anchor, anchor + """
            // Read the stage once per actual trace. Standalone and single-card
            // controls never call the bridge, even if an earlier stage used it.
            let p63_active = p3_active && crate::renderer::p63_enabled();
            if p63_active && (!crate::renderer::p63_requested() || !p62_active ||
                crate::renderer::p41_mode() != 2 || options.rate != 1 ||
                (p3_worker && !local) || gpu.p41_copy.is_none()) {
                return Err("P6.3 requires full-density P6.2 with local worker and both DMA queues".into());
            }""")
    anchor = """                        clock.mark(d, cmd, f, 0);
                        if p3_worker {
                            for (i, &(lo, hi)) in bands.iter().enumerate() {"""
    text = once(text, anchor, """                        clock.mark(d, cmd, f, 0);
                        if p3_worker {
                            if p63_active {
                                // All dense and global sparse probes, optional audit copies,
                                // poison clears and query resets precede the direct signal.
                                // Do not touch the submitted cmd again. dispatch_band rebinds
                                // its pipeline, descriptor set and every push constant.
                                let next = bridge::p63_export_direct(gpu, f, key, p3_cmd, planes)?;
                                if next == vk::CommandBuffer::null() || next == p3_cmd {
                                    return Err("P6.3 missing bounce continuation after direct".into());
                                }
                                p3_cmd = next;
                            }
                            for (i, &(lo, hi)) in bands.iter().enumerate() {""")
    # In this path n=1 is a no-op on the worker. Validate all ordering
    # boundaries used by the continuation, including the no-readback path.
    markers = [
        "let p63_active = p3_active && crate::renderer::p63_enabled();",
        "if n == 0 && local {",
        "if n == 1 && local {",
        "audit.copy(d,cmd,self.openness.buffer,met_buffer,layer_at);",
        "let planes = [targets.around.image, targets.specular.image, targets.direct.image];",
        "let dispatch_band = |cb:",
        "d.cmd_bind_pipeline(cb,",
        "d.cmd_bind_descriptor_sets(cb,",
        "d.cmd_push_constants(cb,",
        "d.cmd_dispatch(cb,",
        "for image in [planes[0],planes[1]]",
        "clock.mark(d, cmd, f, 0);",
        "bridge::p63_export_direct(",
        "p3_cmd = next;",
        "bridge::p41_stamp(gpu, f, key, p3_cmd, i, true)?;",
        "dispatch_band(p3_cmd, lo, hi);",
        "bridge::p41_stamp(gpu, f, key, p3_cmd, i, false)?;",
        "bridge::export(gpu, f, key, i, p3_cmd, planes)?;",
        "bridge::p41_primary(gpu, f, key, cmd)?;",
        "bridge::merge(gpu, f, received, local, planes)?;",
        "clock.mark(d, p3_cmd, f, 2);",
        ".p62_copy(d, p3_cmd, targets,",
        "let cmd = p3_cmd;",
        "self.denoise(gpu, cmd, f, scene, &constants, options)?;",
    ]
    position = text.index("    pub fn record(")
    for marker in markers:
        position = text.index(marker, position) + len(marker)
    return text


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    if (tree / ".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock","upstream","build/p0","build/p2","build/p3","build/p4","build/p4-scan",
             "build/p41","build/p4next","build/p5","build/p62")):
        raise ValueError("P6.3 requires a private source archive")
    file = tree / "crates/render/src/trace.rs"
    if not file.resolve().is_relative_to(tree):
        raise ValueError("P6.3 source outside archive")
    source = instrument(file.read_text(encoding="utf-8"))
    file.write_text(source, encoding="utf-8", newline="\n")
