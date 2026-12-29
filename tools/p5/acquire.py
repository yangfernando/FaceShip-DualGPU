"""Honor Streamline 2.14.16 DLSS-G guide section 16 on the presenting queue only."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(source, key, value):
    if source.count(key) != 1:
        raise ValueError(f"P5 acquire hook changed: {key[:90]!r}")
    return source.replace(key, value)


def renderer(source):
    # Keep one immutable decision for this acquired image. FrameGen::presenting
    # can switch modes later in the same frame (e.g. while the menu is open).
    key = "        let mut target = None;"
    source = once(source, key, key + """
        let p5_dlssg = self.streamline.is_some() &&
            matches!(&self.framegen, Some(crate::framegen::FrameGen::Dlss(_)));
        let mut p5_acquire_consumed = false;""")
    key = """                    Ok((index, suboptimal)) => {
                        target = Some(index);"""
    source = once(source, key, key + """
                        // P3 can submit the head of the frame before the final
                        // swapchain blit. A wait-only batch orders all later
                        // commands on this graphics queue, including that head.
                        // No host wait, no dependence on any unsent worker signal.
                        if p5_dlssg && self.gpu.p3_bridge.is_some() {
                            let wait = [vk::SemaphoreSubmitInfo::default()
                                .semaphore(self.frames[f].acquired)
                                .stage_mask(vk::PipelineStageFlags2::ALL_COMMANDS)];
                            let prefix = [vk::SubmitInfo2::default().wait_semaphore_infos(&wait)];
                            unsafe { d.queue_submit2(self.gpu.queue, &prefix, vk::Fence::null()) }
                                .map_err(vk_err("P5 DLSS-G acquire wait"))?;
                            p5_acquire_consumed = true;
                        }""")
    key = """            let first_use = vk::PipelineStageFlags2::ALL_TRANSFER | vk::PipelineStageFlags2::COLOR_ATTACHMENT_OUTPUT;
            waits.push(vk::SemaphoreSubmitInfo::default().semaphore(self.frames[f].acquired).stage_mask(first_use));"""
    source = once(source, key, """            // Single-device DLSS-G submits its whole frame here.
            // A binary acquire semaphore must be consumed exactly once.
            if !p5_acquire_consumed {
                let first_use = if p5_dlssg { vk::PipelineStageFlags2::ALL_COMMANDS } else {
                    vk::PipelineStageFlags2::ALL_TRANSFER | vk::PipelineStageFlags2::COLOR_ATTACHMENT_OUTPUT
                };
                waits.push(vk::SemaphoreSubmitInfo::default().semaphore(self.frames[f].acquired).stage_mask(first_use));
            }""")
    key = "        self.frames[f].submitted = true;"
    source = once(source, key, key + """
        if p5_dlssg && target.is_some() && crate::p5_logging() {
            eprintln!("[p5-acquire] game_frame={} slot={f} prefix={} final={} scope=all",
                frame.number, p5_acquire_consumed as u8, (!p5_acquire_consumed) as u8);
        }""")
    if not (source.index("let acquired = self.gpu.acquire(sc, self.frames[f].acquired);")
            < source.index("p5_acquire_consumed = true;") < source.index("self.p3_worker_first(frame, blended, show)?;")
            < source.index("if !p5_acquire_consumed {") < source.index("[p5-acquire]")):
        raise ValueError("P5 acquire or frame-submission order changed")
    return source


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    if (tree / ".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan", "build/p41", "build/p4next")):
        raise ValueError("P5 acquire requires an isolated source tree")
    file = tree / "crates/render/src/renderer.rs"
    if not file.resolve().is_relative_to(tree):
        raise ValueError("P5 acquire hook outside source archive")
    result = renderer(file.read_text(encoding="utf-8"))
    file.write_text(result, encoding="utf-8", newline="\n")
