"""Move the direct image into its own DMA packet before worker bounce."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    bridge = (tree / "crates/render/src/p3_bridge.rs").resolve()
    if not bridge.is_relative_to(tree) or (tree / ".git").exists() or any(
        tree.is_relative_to(root / p) for p in (
            "stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4",
            "build/p4-scan", "build/p41", "build/p4next", "build/p5", "build/p62",
        )
    ):
        raise ValueError("P6.3 requires an isolated disposable archive")
    src = bridge.read_text(encoding="utf-8")

    def replace(before, after, count=1):
        nonlocal src
        if src.count(before) != count:
            raise ValueError(f"P6.3 expected {count} occurrences of {before!r}")
        src = src.replace(before, after)

    # One additional imported Region and one producer + consumer fence per
    # host slot, and a distinct DMA command/gate per renderer frame slot.
    replace("SLOTS * COUNT", "SLOTS * P63_PACKETS", 4)
    replace("key.slot() * COUNT + i", "key.slot() * P63_PACKETS + i")
    replace("let base = slot * COUNT;", "let base = slot * P63_PACKETS;")
    replace("(FRAMES_IN_FLIGHT * COUNT) as u32", "(FRAMES_IN_FLIGHT * P63_PACKETS) as u32")
    replace("self.commands[f * COUNT + i]", "self.commands[f * P63_PACKETS + i]")
    replace("for _ in 0..FRAMES_IN_FLIGHT * (COUNT + 1)",
            "for _ in 0..FRAMES_IN_FLIGHT * (P63_PACKETS + 1)")
    replace("self.semaphores[f * (COUNT + 1) + i]", "self.semaphores[f * (P63_PACKETS + 1) + i]")
    replace("self.gate(f, COUNT)", "self.gate(f, P63_PACKETS)")

    # Worker starts a frame with packet COUNT in early mode. The normal
    # branch starts with packet zero. Pending.exported counts bounce only.
    replace("struct Pending {", "struct Pending {\n    early: bool,")
    replace("pub fn export(", "fn p63_export(")
    replace('    let band = *bands.get(i).ok_or("P3 bad export band")?;', """    let early = crate::renderer::p63_enabled();
    let prefix = early && i == COUNT;
    let band = if prefix { p63_rows(key) } else { *bands.get(i).ok_or("P3 bad export band")? };
    let payload = p63_images(&images[..planes], early, i);""")
    replace("    if i == 0 {", "    if prefix || (!early && i == 0) {")
    replace("        state.pending = Some(Pending {", "        state.pending = Some(Pending {\n            early,")
    replace("        || pending.exported != i", """        || pending.early != early
        || (!prefix && pending.exported != i)
        || (early && i == 0 && cmd != state.worker.cmds[f * (COUNT + 1) + COUNT])""")
    replace("|| (i > 0 && cmd != state.worker.cmds", "|| (!prefix && i > 0 && cmd != state.worker.cmds")
    replace("        key.height.div_ceil(COUNT as u32)",
            "        if prefix { key.height } else { key.height.div_ceil(COUNT as u32) }")
    replace("let reserve = if crate::renderer::p62_requested()",
            "let reserve = if early { payload.len() } else if crate::renderer::p62_requested()")
    replace("    let active=worker.dma.active(f,key)?;", """    if prefix {
        // Reset all slot timestamps on the graphics queue before signaling
        // the first DMA gate. Do not reset again during the first bounce.
        worker.dma.start(f, key, cmd)?;
    }
    let active=worker.dma.active(f,key)?;""")
    replace("worker.copy(transfer,&images[..planes],", "worker.copy(transfer,payload,")
    replace("    pending.exported += 1;", "    if !prefix { pending.exported += 1; }")
    replace("if dma.worker && i == 0 && begin {",
            "if dma.worker && i == 0 && begin && !crate::renderer::p63_enabled() {")
    replace("if parent.key != key || parent.planes", """if parent.key != key || parent.early != crate::renderer::p63_enabled()
        || parent.planes""")

    # Primary starts its bounce, then submits one direct DMA followed by the
    # usual bounce copies. Only the first packet consumes the primary gate.
    # All packets are ordered on the same queue and share the terminal join.
    replace("    if pending.key != key || pending.planes != planes", """    let early = crate::renderer::p63_enabled();
    if pending.key != key || pending.early != early || pending.planes != planes""")
    replace("    let base = slot * P63_PACKETS;", """    let base = slot * P63_PACKETS;
    let packets = || early.then(|| (COUNT, p63_rows(key))).into_iter()
        .chain(bands.iter().copied().enumerate());""")
    replace("    for (i, &band) in bands.iter().enumerate() {", """    for (i, band) in packets() {
        let payload = p63_images(&images[..planes], early, i);
        let packet_bytes = p62_bytes(key.width, band.1 - band.0, payload.len());""", 2)
    replace("r.capacity < key.bytes(band)", "r.capacity < packet_bytes")
    replace("master.copy(copy,&images[..planes],", "master.copy(copy,payload,")
    replace("(i==0).then(||master.dma.gate(f,0))",
            "(p63_order(early,i)==0).then(||master.dma.gate(f,0))")
    replace("        bytes += key.bytes(band);", "        bytes += packet_bytes;")
    _timing(replace)
    src += "\n" + (HERE / "early.rs").read_text(encoding="utf-8")
    bridge.write_text(src, encoding="utf-8", newline="\n")


def _timing(replace):
    replace("const P41_STRIDE: usize = COUNT * 4;", "const P41_STRIDE: usize = (COUNT + P63_PACKETS) * 2;")
    replace("struct DmaTag {", "struct DmaTag {\n    early: bool,")
    replace("if tag.key != key || tag.mode != crate::renderer::p41_mode() {",
            "if tag.key != key || tag.mode != crate::renderer::p41_mode() || tag.early != crate::renderer::p63_enabled() {")
    replace("self.pending[f] = Some(DmaTag {", """self.pending[f] = Some(DmaTag {
            early: crate::renderer::p63_enabled(),""")
    replace("        self.write(cb, f * P41_STRIDE + COUNT * 2 + i * 2 + usize::from(after));", """        let early = self.pending[f].is_some_and(|tag| tag.early);
        self.write(cb, f * P41_STRIDE + COUNT * 2 + p63_order(early,i) * 2 + usize::from(after));""")
    replace("let copy = &mut copy[..tag.segments * 2];",
            "let copy = &mut copy[..(tag.segments + usize::from(tag.early)) * 2];")
    replace("""        let (bounce_us, copy_us, overlap_us) = p41_time(bounce, copy, self.bits, self.period)?;
        if p44_enabled() {
            p44_dma(self.worker, tag.key, tag.mode, bounce_us, copy_us, overlap_us);
        }""", """        let (bounce_us, total_copy_us, total_overlap_us) =
            p41_time(bounce, copy, self.bits, self.period)?;
        if p44_enabled() {
            p44_dma(self.worker, tag.key, tag.mode, bounce_us, total_copy_us, total_overlap_us);
        }
        let (direct, copy) = copy.split_at(usize::from(tag.early) * 2);
        let (copy_us, overlap_us) = if tag.early {
            let (_, direct_us, direct_overlap_us) = p41_time(bounce, direct, self.bits, self.period)?;
            let (lo, hi) = p63_rows(tag.key);
            let direct_bytes = p62_bytes(tag.key.width, hi - lo, 1);
            let bounce_bytes = direct_bytes * 2;
            if tag.bytes != direct_bytes + bounce_bytes || tag.mode != 2 {
                return Err("P6.3 inconsistent timed payload".into());
            }
            eprintln!(
                "[p63-early] trace_frame={} game_frame={} worker={} pci={} slot={f} family={} lo={lo} hi={hi} segments={} direct_bytes={direct_bytes} bounce_bytes={bounce_bytes} bytes={} direct_ticks={},{} direct_us={direct_us:.6} direct_overlap_us={direct_overlap_us:.6} total_copy_us={total_copy_us:.6} total_overlap_us={total_overlap_us:.6}",
                tag.key.trace, tag.key.game, u8::from(self.worker), self.pci, self.family,
                tag.segments, tag.bytes, direct[0], direct[1]
            );
            (total_copy_us - direct_us, total_overlap_us - direct_overlap_us)
        } else {
            (total_copy_us, total_overlap_us)
        };""")
