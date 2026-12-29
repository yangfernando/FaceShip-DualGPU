"""Install the standalone P6.10 bit-preserving transfer shader in a private tree."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    compiler = (tree/"tools/shaders/src/main.rs").resolve()
    dest = (tree/"crates/render/shaders/p610.wgsl").resolve()
    if (tree/".git").exists() or any(not p.is_relative_to(tree) for p in (dest,compiler)) or any(
        tree.is_relative_to(root/p) for p in ("stock","upstream")) or (
            tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p610")):
        raise ValueError("use a private P6.10 source archive")
    text = compiler.read_text(encoding="utf-8")
    key = '"sky_albedo", "clear", "linear", "steady"]'
    if text.count(key) != 1 or '"p610"' in text or dest.exists():
        raise ValueError("unknown shader list or already installed P6.10 codec")
    text = text.replace(key,key[:-1]+', "p610"]')
    dest.write_bytes((HERE/"codec.wgsl").read_bytes())
    compiler.write_text(text,encoding="utf-8",newline="\n")
