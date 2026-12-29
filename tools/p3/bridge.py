"""Install the P3 transport module in a disposable, P2-patched archive."""
from pathlib import Path


def patch(tree: Path):
    tree = tree.resolve()
    if (tree / ".git").exists():
        raise ValueError("P3 requires an isolated source archive")
    src = tree / "crates/render/src"
    lib = src / "lib.rs"
    module = src / "p3_bridge.rs"
    if not lib.resolve().is_relative_to(tree) or module.exists():
        raise ValueError("Invalid or already patched P3 render tree")
    text = lib.read_text(encoding="utf-8")
    if text.count("mod gpu;") != 1 or "mod p3_bridge;" in text:
        raise ValueError("Unexpected render module layout")
    with module.open("xb") as out:
        out.write(Path(__file__).with_suffix(".rs").read_bytes())
    lib.write_text(text.replace("mod gpu;", "mod gpu;\nmod p3_bridge;"),
                   encoding="utf-8", newline="\n")
