"""Native direct-lighting switch and optional frozen comparison stages, after P4.1."""
from pathlib import Path


def replace(text, old, new):
    if text.count(old)!=1:
        raise ValueError(f"unknown stage anchor {old}")
    return text.replace(old,new)


def patch(tree):
    root=Path(__file__).resolve().parents[2]
    file=tree/'crates/render/src/renderer.rs'
    if not file.resolve().is_relative_to(root/"build/p62"):
        raise ValueError("P6.2 needs an isolated source tree")
    s=file.read_text(encoding="utf-8")
    s+="""
// A comparison may change the payload only after BOTH devices and the
// transfer queues have drained. Other runs never override the process setting.
static P62_DISABLED: std::sync::atomic::AtomicBool=std::sync::atomic::AtomicBool::new(false);
pub(crate) fn p62_requested()->bool {
    static ENABLED: std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    *ENABLED.get_or_init(||std::env::var("SB4_P62").as_deref()==Ok("1"))
}
pub(crate) fn p62_enabled()->bool {
    p62_requested() && !P62_DISABLED.load(std::sync::atomic::Ordering::Acquire)
}
fn p62_switch(active:bool) {
    P62_DISABLED.store(!active,std::sync::atomic::Ordering::Release);
}
"""
    s=replace(s,"        let modes = p41_modes()?;", """        let compare=std::env::var("SB4_P62_COMPARE").as_deref()==Ok("1");
        if compare && (!p62_requested() || crate::p3_bridge::p44_enabled() ||
            std::env::var("SB4_LOCAL_WORKER").as_deref()!=Ok("1")) {
            return Err("P6.2 comparison needs direct and local worker with a fixed cut".into());
        }
        let modes = if compare { vec![2,2] } else {p41_modes()?};""")
    s=replace(s,"            self.p41_measure(frame, blended, config, index, mode, 2)?;", """            if compare {
                p62_switch(index==1);
                eprintln!("[p62-stage] index={index} dual=1 direct={}",p62_enabled() as u8);
            }
            self.p41_measure(frame, blended, config, index, mode, 2)?;""")
    s=replace(s,"        let single = self.p41_measure(frame, blended, config, modes.len(), 0, 1)", """        p62_switch(false);
        if compare { eprintln!("[p62-stage] index=2 dual=0 direct=0"); }
        let single = self.p41_measure(frame, blended, config, modes.len(), 0, 1)""")
    s=replace(s,"            p41_override(None);","            p62_switch(true);\n            p41_override(None);")
    file.write_text(s,encoding="utf-8",newline="\n")
