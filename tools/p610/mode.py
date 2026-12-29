"""One immutable live switch plus benchmark overrides at drained stage boundaries."""
from pathlib import Path

HERE=Path(__file__).resolve().parent

def patch(tree):
    file=tree/"crates/render/src/renderer.rs"
    if not file.resolve().is_relative_to(HERE.parents[1]/"build/p610"):
        raise ValueError("unexpected build root")
    s=file.read_text(encoding="utf-8")
    def once(key,replacement):
        nonlocal s
        if s.count(key)!=1: raise ValueError("P6.10 unexpected mode anchor "+key)
        s=s.replace(key,replacement)
    once("p68_stage(None);","p610_stage(None); p68_stage(None);")
    once("let (flags,label) = match variant.as_bytes().first() {","""let (compress,variant)=match variant.as_bytes().first() {
                Some(b'z') => (1,&variant[1..]),
                Some(b'h') => (2,&variant[1..]),
                _ => (0,variant),
            };
            p610_stage(Some(compress));
            let (flags,label) = match variant.as_bytes().first() {""")
    once("p68_stage(Some(0));", "p610_stage(Some(0)); p68_stage(Some(0));")
    s+="""
static P610_STAGE:std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(255);
fn p610_stage(v:Option<u8>) {
    P610_STAGE.store(v.unwrap_or(255),std::sync::atomic::Ordering::Release);
}
fn p610_mode()->u8 {
    static LIVE:std::sync::OnceLock<u8> = std::sync::OnceLock::new();
    let value=P610_STAGE.load(std::sync::atomic::Ordering::Acquire);
    if value!=255 {return value;}
    *LIVE.get_or_init(|| {
        if std::env::var("SB4_P610").as_deref()!=Ok("1") {0}
        else if std::env::var("SB4_P610_HYBRID").as_deref()==Ok("1") {2}
        else {1}
    })
}
pub(crate) fn p610_enabled()->bool { p610_mode()!=0 }
pub(crate) fn p610_hybrid()->bool { p610_mode()==2 }
"""
    file.write_text(s,encoding="utf-8",newline="\n")
