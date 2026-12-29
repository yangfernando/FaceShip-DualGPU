"""Optional P4 cut sweep, applied only after fixed.patch and telemetry.patch."""

from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def once(source, key, value):
    if source.count(key) != 1:
        raise ValueError(f"expected a unique P4 sweep anchor: {key!r}")
    return source.replace(key, value)


def patch(tree: Path):
    tree = tree.resolve()
    protected = ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4")
    if (tree / ".git").exists() or any(tree.is_relative_to(ROOT / path) for path in protected):
        raise ValueError("use a fresh sweep archive outside existing builds")
    src = tree / "crates/render/src"
    renderer = src / "renderer.rs"
    timer = src / "p2_split_timer.rs"
    if not all(path.resolve().is_relative_to(tree) for path in (renderer, timer)):
        raise ValueError("sweep source outside the temporary archive")
    draw = renderer.read_text(encoding="utf-8")
    timing = timer.read_text(encoding="utf-8")
    draw = once(draw, "        if config.suite && (self.p2_child.is_none()", """
        if p4_splits()?.is_some() && (config.suite || self.p2_child.is_none()
            || self.gpu.p3_bridge.is_none() || !crate::p3_bridge::enabled()) {
            return Err("P4 fixed splits need dual mode without SB4_P4_SUITE".into());
        }
        if config.suite && (self.p2_child.is_none()""")
    anchor = "        if !config.suite {"
    draw = once(draw, anchor, """        if let Some(cuts) = p4_splits()? {
            return self.p4_sweep(frame, blended, config, cuts);
        }
""" + anchor)
    if "fn p4_sweep(" in draw or "crate::renderer::p4_cut()" in timing:
        raise ValueError("sweep already applied")
    draw += "\n" + (HERE / "sweep.rs").read_text(encoding="utf-8")
    # Override the percentage before the OnceLock used for the normal route.
    # Both devices see the same thread-local value throughout a complete stage.
    anchor = "    if crate::renderer::p4_mode() == Some(0) { return Ok(0); }"
    timing = once(timing, anchor, """    if let Some(percent) = crate::renderer::p4_cut() {
        if crate::renderer::p4_mode() != Some(2) {
            return Err("P4 fixed cut outside dual stage".into());
        }
        return Ok(percent);
    }
""" + anchor)
    renderer.write_text(draw, encoding="utf-8", newline="\n")
    timer.write_text(timing, encoding="utf-8", newline="\n")
