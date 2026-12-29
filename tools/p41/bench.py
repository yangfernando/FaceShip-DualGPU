"""Layer the P4.1 comparison on top of fixed+telemetry in a disposable tree."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P4.1 benchmark requires a single anchor {key[:80]!r}")
    return text.replace(key, value)


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree / ".git").exists() or any(tree.is_relative_to(root / path) for path in
            ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan")):
        raise ValueError("P4.1 requires a fresh private build tree")
    file = tree / "crates/render/src/renderer.rs"
    if not file.resolve().is_relative_to(tree):
        raise ValueError("P4.1 renderer outside source tree")
    source = file.read_text(encoding="utf-8")
    if "fn p41_benchmark(" in source:
        raise ValueError("P4.1 benchmark already installed")
    key = "        if config.suite && (self.p2_child.is_none()"
    source = once(source, key, """        if p41_bench_enabled() {
            if config.suite || self.p2_child.is_none() || self.gpu.p3_bridge.is_none() || p41_mode() != 2 {
                return Err("P4.1 benchmark needs both DMA queues at startup and no P4 suite".into());
            }
            p41_modes()?;
        }
""" + key)
    key = "        if !config.suite {"
    source = once(source, key, """        if p41_bench_enabled() {
            let result = self.p41_benchmark(frame, blended, config);
            p41_override(None);
            return result;
        }
""" + key)
    key = "            Ok(()) => if let Some(t) = self.tracer.as_mut() { t.p2_flush(&self.gpu); },"
    source = once(source, key, """            Ok(()) => {
                if let Some(t) = self.tracer.as_mut() { t.p2_flush(&self.gpu); }
                if let Err(e) = crate::p3_bridge::p41_drain(&self.gpu) {
                    eprintln!("[p41-error] DMA queries at exit: {e}");
                }
            },""")
    source += "\n" + (HERE / "bench.rs").read_text(encoding="utf-8")
    file.write_text(source, encoding="utf-8", newline="\n")
