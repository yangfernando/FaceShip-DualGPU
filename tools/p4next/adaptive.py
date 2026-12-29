"""Install P4.4 GPU-feedback scheduling in a fresh P4-next source archive."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(src, before, replacement):
    if src.count(before) != 1:
        raise ValueError(f"adaptive: expected unique anchor {before[:80]!r}")
    return src.replace(before, replacement)


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    if (tree/".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan", "build/p41")):
        raise ValueError("P4.4 requires a disposable copy")
    src = tree / "crates/render/src"
    trace, timing, bridge = (src / name for name in ("trace.rs", "p2_split_timer.rs", "p3_bridge.rs"))
    if not all(p.resolve().is_relative_to(tree) for p in (trace, timing, bridge)):
        raise ValueError("unexpected adaptive source location")
    body, times, dma = (p.read_text(encoding="utf-8") for p in (trace,timing,bridge))
    if "p44_plan(" in body:
        raise ValueError("adaptive scheduler already installed")
    # Decide before the local direct bounds are built. Both renderers call this
    # at the same trace number. Only the worker advances the controller.
    anchor = "        let p2_percent = p2_percentage()?;"
    body = once(body, anchor, anchor + """
        let p2_percent = if p3_active && crate::p3_bridge::p44_enabled() {
            let audit = p2_selected(scene.p2_game_frame)?
                || p4_index.is_some_and(|(b,i)|p4_audit(b,i,false));
            crate::p3_bridge::p44_plan(gpu, self.frame, scene.p2_game_frame, scene.p2_resources,
                extent.width, rows, options.rate, options.paths, options.bounces,
                p2_percent, !self.went_on || !scene.continued, audit)?
        } else {p2_percent};""")
    anchor = '            eprintln!("[p3-timing] trace_frame='
    times = once(times, anchor, """            if crate::p3_bridge::p44_enabled() {
                crate::p3_bridge::p44_timing(gpu.p2_worker, tag.trace_frame, tag.game_frame,
                    tag.split, us(0), us(1));
            }
""" + anchor)
    anchor = "        let (bounce_us, copy_us, overlap_us) = p41_time(bounce, copy, self.bits, self.period)?;"
    dma = once(dma, anchor, anchor + """
        if p44_enabled() {
            p44_dma(self.worker, tag.key, tag.mode, bounce_us, copy_us, overlap_us);
        }""")
    # Do not let a one-percent shift repeatedly replace imported pages. Retain
    # P3's ownership fence before allocation, adjustment and write. Copy commands
    # continue using the exact current range rather than the reserved capacity.
    anchor = "    let size = key.bytes(band);"
    dma = once(dma, anchor, """    let size = if p44_enabled() {
        key.bytes((0, key.height.div_ceil(COUNT as u32)))
    } else { key.bytes(band) };""")
    dma += "\n" + (HERE / "adaptive.rs").read_text(encoding="utf-8")
    for path, data in ((trace,body),(timing,times),(bridge,dma)):
        path.write_text(data, encoding="utf-8", newline="\n")
