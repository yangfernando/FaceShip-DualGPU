"""Extend the generated P5 bridge with an optional third RGBA16F plane."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    bridge = (tree / "crates/render/src/p3_bridge.rs").resolve()
    if not bridge.is_relative_to(tree) or (tree / ".git").exists() or any(
        tree.is_relative_to(root / p) for p in (
            "stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4",
            "build/p4-scan", "build/p41", "build/p4next", "build/p5",
        )
    ):
        raise ValueError("P6.2 transport requires a disposable source copy")
    src = bridge.read_text(encoding="utf-8")

    def replace(before, after, count=1):
        nonlocal src
        if src.count(before) != count:
            raise ValueError(f"P6.2 transport expected {count} occurrences of {before!r}")
        src = src.replace(before, after)

    # Record the current payload when the producer starts. A changed payload
    # must be rejected before prefix submission, even for matching frame keys.
    replace("        if self.trace == 0", """        if crate::trace::p62_enabled() && self.rate != 1 {
            return Err("P6.2 direct transfer requires native rate=1".into());
        }
        if self.trace == 0""")
    replace("u64::from(self.width) * u64::from(end - start) * 16",
            "p62_bytes(self.width, end - start, p62_planes())")
    replace("        images: [vk::Image; 2],\n        buffer: vk::Buffer,",
            "        images: &[vk::Image],\n        buffer: vk::Buffer,")
    replace("images.into_iter().enumerate()", "images.iter().copied().enumerate()")
    replace("[vk::Image; 2]", "[vk::Image; 3]", 4)
    replace("struct Pending {\n    key: Key,", "struct Pending {\n    planes: usize,\n    key: Key,")
    replace("        state.pending = Some(Pending {", "        state.pending = Some(Pending {\n            planes,")
    replace("        || pending.f != f", "        || pending.planes != planes\n        || pending.f != f")
    replace("if pending.key != key || pending.exported != bands.len()",
            "if pending.key != key || pending.planes != planes || pending.exported != bands.len()")
    replace("if parent.key != key || parent.exported != key.bands().len()",
            "if parent.key != key || parent.planes != p62_planes() || parent.exported != key.bands().len()")
    replace("images: [vk::Image; 3]) -> Result<()> {", "images: &[vk::Image]) -> Result<()> {")
    replace("|| images[0] == images[1]",
            "|| images.iter().enumerate().any(|(i, image)| images[..i].contains(image))")
    replace("command or output pair", "command or output planes")
    replace("    valid_resources(f, cmd, images)?;",
            "    let planes = p62_planes();\n    valid_resources(f, cmd, &images[..planes])?;", 2)
    replace("worker.copy(transfer,images,", "worker.copy(transfer,&images[..planes],")
    replace("master.copy(copy,images,", "master.copy(copy,&images[..planes],")

    # The same memory is imported on both devices. Reserve the largest mode
    # requested for this process. Copies ALWAYS use actual segment dimensions.
    replace("""    let size = if p44_enabled() {
        key.bytes((0, key.height.div_ceil(COUNT as u32)))
    } else { key.bytes(band) };""", """    let rows = if p44_enabled() {
        key.height.div_ceil(COUNT as u32)
    } else { band.1 - band.0 };
    let reserve = if crate::renderer::p62_requested() { 3 } else { planes };
    let size = p62_bytes(key.width, rows, reserve);""")
    replace("    let consume = pending.consume;", """    let consume = pending.consume;
    if planes == 3 {
        let (lo, hi) = if reverse() { (0, key.split) } else { (key.split, key.height) };
        let direct_bytes = p62_bytes(key.width, hi - lo, 1);
        let bounce_bytes = direct_bytes * 2;
        if bytes != bounce_bytes + direct_bytes {
            return Err("P6.2 incomplete row coverage".into());
        }
        eprintln!(
            "[p62-transfer] trace_frame={} game_frame={} slot={slot} worker_f={} primary_f={f} lo={lo} hi={hi} width={} height={} segments={} planes={planes} direct_bytes={direct_bytes} bounce_bytes={bounce_bytes} bytes={bytes}",
            key.trace, key.game, pending.f, key.width, key.height, bands.len()
        );
    }""")
    src += "\n" + (HERE / "transport.rs").read_text(encoding="utf-8")
    bridge.write_text(src, encoding="utf-8", newline="\n")
