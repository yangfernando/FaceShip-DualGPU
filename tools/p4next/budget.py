"""Extend the experimental path budget in a disposable, P4.1-derived build."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P4.5 budget: expected one anchor {key[:80]!r}")
    return text.replace(key, value)


def options(text):
    text = once(text, "paths a pixel, 1 to 4", "paths a pixel, 1 to 8")
    text = once(text, 'var("SB4_PT_PATHS").and_then(|v| v.parse().ok()).unwrap_or(1),',
                'var("SB4_PT_PATHS").map_or(1, |v| v.parse::<u32>().unwrap_or(0)),')
    return once(text, """                let options = trace::Options {
                    bounces: u32::from(self.settings.path_tracing.bounces.clamp(1, 4)),""",
                """                // Keep the launcher/menu's normal 1..4 setting untouched.
                // Only the experimental process may override its effective value.
                static P45_BOUNCES: std::sync::OnceLock<Option<u32>> = std::sync::OnceLock::new();
                let override_count = P45_BOUNCES.get_or_init(|| std::env::var_os("SB4_P4_BOUNCES")
                    .map(|s| s.to_str().and_then(|v| v.parse::<u32>().ok()).unwrap_or(0)));
                let bounces = override_count.unwrap_or_else(|| u32::from(self.settings.path_tracing.bounces.clamp(1, 4)));
                if !(1..=8).contains(&paths) || !(1..=8).contains(&bounces) {
                    return Err("P4.5 requires 1..8 paths and 1..8 bounces".into());
                }
                let options = trace::Options {
                    bounces,""")


def tracer(text):
    text = once(text, "pub struct Tracer {", """pub struct Tracer {
    p45_logged: Option<(u32, u32, u32)>,""")
    text = once(text, "        Ok(Tracer {", """        Ok(Tracer {
            p45_logged: None,""")
    text = once(text, "the average of, 1 to 4 (a development aid,", "the average of, 1 to 8 (a development aid,")
    text = once(text, "paths: options.paths.clamp(1, 4),", "paths: options.paths.clamp(1, 8),")
    text = once(text, "bounces: options.bounces,", "bounces: options.bounces.clamp(1, 8),")
    anchor = "        let constant_bytes: &[u8] = unsafe {"
    return once(text, anchor, """        let p45_budget = (constants.paths, constants.bounces, constants.rate);
        if self.p45_logged != Some(p45_budget) {
            eprintln!("[p45-budget] worker={} pci={} paths={} bounces={} rate={} game_frame={} trace_frame={}",
                      gpu.p2_worker as u8, gpu.p2_pci, constants.paths, constants.bounces,
                      constants.rate, scene.p2_game_frame, self.frame);
            self.p45_logged = Some(p45_budget);
        }
""" + anchor)


def bridge(text):
    for field in ("paths", "bounces"):
        text = once(text, f"!(1..=4).contains(&self.{field})", f"!(1..=8).contains(&self.{field})")
    return once(text, "    fn sequence_and_budget() {", """    fn p45_budget_edges() {
        let k = example();
        for paths in 0..=9 {
            for bounces in 0..=9 {
                let valid = (1..=8).contains(&paths) && (1..=8).contains(&bounces);
                assert_eq!((Key { paths, bounces, ..k }).validate().is_ok(), valid);
            }
        }
    }
    #[test]
    fn sequence_and_budget() {""")


def shader(text):
    # even_pair uses an arithmetic dimension, not an array of four sample pairs.
    # The existing accumulation and normalization already use the loop bound.
    text = once(text, "let paths = clamp(trace.paths, 1u, 4u);", "let paths = clamp(trace.paths, 1u, 8u);")
    return once(text, "bounce < trace.bounces; bounce++", "bounce < clamp(trace.bounces, 1u, 8u); bounce++")


def patch(tree: Path):
    tree = tree.resolve()
    protected = ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan", "build/p41")
    if (tree / ".git").exists() or any(tree.is_relative_to(ROOT / name) for name in protected):
        raise ValueError("P4.5 requires a fresh private source tree")
    render = tree / "crates/render"
    transformed = {}
    for name, function in (("src/renderer.rs",options), ("src/trace.rs",tracer),
                           ("src/p3_bridge.rs",bridge), ("shaders/pathtrace.wgsl",shader)):
        file = render / name
        if not file.resolve().is_relative_to(tree):
            raise ValueError("P4.5 source outside build tree")
        transformed[file] = function(file.read_text(encoding="utf-8"))
    for path, data in transformed.items():
        path.write_text(data, encoding="utf-8", newline="\n")
