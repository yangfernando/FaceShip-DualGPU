"""Enable five next-start rendering preferences only in a profiled game process."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P5 menu anchor changed: {key[:90]!r}")
    return text.replace(key, value)


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree / ".git").exists() or any(tree.is_relative_to(root / p) for p in
            ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan", "build/p41", "build/p4next")):
        raise ValueError("P5 menu requires a private source archive")
    file = tree / "crates/look/src/settings.rs"
    if not file.resolve().is_relative_to(tree):
        raise ValueError("P5 menu outside source tree")
    s = file.read_text(encoding="utf-8")
    # Preserve the non-profile UI verbatim. Profile controls never mutate the
    # renderer or its normal 1..4 bounce field while a game is in progress.
    anchor = '            page::switch_row(ui, cx, rows, "Path tracing", "path_tracing", &mut graphics.path_tracing);'
    s = once(s, anchor, """            if let Some(path) = p5_profile_path(host) {
                p5_preferences(ui, cx, rows, &path);
            } else {
""" + anchor)
    anchor = '            page::switch_row(ui, cx, rows, "Drop shadow when jumping",'
    s = once(s, anchor, "            }\n" + anchor)
    # Resetting the ordinary graphics page should not disable live PT and
    # trigger the P3 guard. The independent profile is changed only by its rows.
    anchor = "                let texture_pack_folder = g.texture_pack_folder.take();"
    s = once(s, anchor, """                let p5_running = (g.path_tracing, g.path_tracing_bounces);
""" + anchor)
    anchor = "                    ..defaults.graphics\n                };"
    s = once(s, anchor, anchor + """
                if p5_profile_path(host).is_some() {
                    (g.path_tracing, g.path_tracing_bounces) = p5_running;
                }""")
    file.write_text(s + "\n" + (HERE / "menu.rs").read_text(encoding="utf-8"),
                    encoding="utf-8", newline="\n")
