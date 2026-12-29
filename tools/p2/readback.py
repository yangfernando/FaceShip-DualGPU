"""Install sparse readbacks in the temporary P2 tree after split.patch and mirror.patch."""

from pathlib import Path


def patch(tree: Path):
    root = Path(__file__).resolve().parents[2]
    if tree.resolve() in (root / "upstream", root / "stock"):
        raise ValueError("P2 requires an isolated source tree")
    dest = tree / "crates/render/src/trace.rs"
    text = dest.read_text(encoding="utf-8")
    template = Path(__file__).with_suffix(".rs").read_text(encoding="utf-8")
    changes = [
        ("pub struct Scene {", """pub struct Scene {
    pub p2_game_frame: u64,
    pub p2_resources: u64,"""),
        ("pub struct Tracer {", """pub struct Tracer {
    p2_readback: [Option<P2Readback>; FRAMES_IN_FLIGHT],"""),
        ("Ok(Tracer {", """Ok(Tracer {
            p2_readback: std::array::from_fn(|_| None),"""),
        ("self.frame += 1;", """self.p2_retire(gpu, f)?;
        self.frame += 1;"""),
        ("vk::ImageUsageFlags::STORAGE | vk::ImageUsageFlags::SAMPLED | vk::ImageUsageFlags::TRANSFER_DST,",
         "vk::ImageUsageFlags::STORAGE | vk::ImageUsageFlags::SAMPLED | vk::ImageUsageFlags::TRANSFER_DST | vk::ImageUsageFlags::TRANSFER_SRC,"),
        ("let openness = Buffer::new(gpu, 32, vk::BufferUsageFlags::STORAGE_BUFFER",
         "let openness = Buffer::new(gpu, 32, vk::BufferUsageFlags::TRANSFER_SRC | vk::BufferUsageFlags::STORAGE_BUFFER"),
        ("draws.max(1) * EMITS_SIZE + (draws + 1) * 4, vk::BufferUsageFlags::STORAGE_BUFFER",
         "draws.max(1) * EMITS_SIZE + (draws + 1) * 4, vk::BufferUsageFlags::TRANSFER_SRC | vk::BufferUsageFlags::STORAGE_BUFFER"),
        ("let memory_barrier = |b: vk::MemoryBarrier2|", """if self.p2_split_timer.is_some() && p2_selected(scene.p2_game_frame)? {
            self.p2_readback[f] = Some(P2Readback::new(gpu, scene, self.frame, &constants, records, constant_bytes)?);
        }
        let memory_barrier = |b: vk::MemoryBarrier2|"""),
        ("let p2_audit = false; // P2_AUDIT_SELECT", "let p2_audit = self.p2_readback[f].is_some();"),
        ("// P2_READBACK_FULL", """if let Some(rb) = self.p2_readback[f].as_mut() {
                                    rb.copy(d, cmd, targets, p2_split, Some([
                                        met_buffer, emits_info[0].buffer, gathered_info[0].buffer, self.openness.buffer,
                                    ]));
                                }"""),
        ("// P2_READBACK_SPLIT", """if let Some(rb) = self.p2_readback[f].as_mut() {
                                    rb.copy(d, cmd, targets, p2_split, None);
                                }"""),
    ]
    for key, value in changes:
        if text.count(key) != 1:
            raise ValueError(f"readback: expected one trace.rs anchor {key!r}, found {text.count(key)}")
        text = text.replace(key, value)
    dest.write_text(text + "\n" + template, encoding="utf-8", newline="\n")
