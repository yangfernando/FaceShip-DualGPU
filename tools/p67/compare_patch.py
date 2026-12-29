"""Install the P6.7 live toggle and a frozen, matched comparison."""
from pathlib import Path

HERE=Path(__file__).resolve().parent

def once(s, key, value):
    if s.count(key)!=1:
        raise ValueError(f"Unknown P6.7 anchor: {key}")
    return s.replace(key,value)

def patch(tree):
    root=HERE.parents[1]
    src=tree/"crates/render/src"
    if not src.resolve().is_relative_to(root/"build/p67"):
        raise ValueError("P6.7 needs an isolated source tree")
    file=src/"renderer.rs"
    s=file.read_text(encoding="utf-8")
    s+=(HERE.parent/"p63/mode.rs").read_text(encoding="utf-8-sig")
    s+=(HERE.parent/"p64/mode.rs").read_text(encoding="utf-8-sig")
    s+=(HERE.parent/"p66/mode.rs").read_text(encoding="utf-8-sig")
    s+=(HERE/"mode.rs").read_text(encoding="utf-8-sig")
    s=once(s,"            p41_override(None);","            p67_stage(None); p66_stage(0); p64_stage(0); p63_stage(None);\n            p41_override(None);")
    start=s.index("        let modes = p41_modes()?;")
    end=s.index("    fn p41_measure(",start)
    s=s[:start]+(HERE/"stages.rs").read_text(encoding="utf-8-sig")+"\n"+s[end:]
    s=once(s,'        let split = if kind == 0 { 0 } else {','        let split = if kind == 0 { 0 } else if let Some(split)=p63_split() { split } else {')
    file.write_text(s,encoding="utf-8",newline="\n")
    timer=src/"p2_split_timer.rs"
    t=timer.read_text(encoding="utf-8")
    key="    if crate::renderer::p4_mode() == Some(0) { return Ok(0); }"
    t=once(t,key,key+"\n    if let Some(pct)=crate::renderer::p63_split() { return Ok(pct); }")
    timer.write_text(t,encoding="utf-8",newline="\n")
