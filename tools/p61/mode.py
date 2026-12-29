"""P6.1 live switches and drained benchmark overrides, preserving P6.10 transport."""
from pathlib import Path
HERE=Path(__file__).resolve().parent

def transform(text):
    def once(key,replacement):
        nonlocal text
        if text.count(key)!=1:
            raise ValueError(f"unrecognized P6.10 anchor {key}")
        text=text.replace(key,replacement)
    once("p610_stage(None);","p61_stage(None); p610_stage(None);")
    once("let (compress,variant)=match variant.as_bytes().first() {","""let (prune,variant)=match variant.as_bytes().first() {
                Some(b'S') => (1,&variant[1..]),
                Some(b'R') => (2,&variant[1..]),
                Some(b'D') => (3,&variant[1..]),
                _ => (0,variant),
            };
            p61_stage(Some(prune));
            let (compress,variant)=match variant.as_bytes().first() {""")
    once("p610_stage(Some(0));", "p61_stage(Some(0)); p610_stage(Some(0));")
    # Identical probes in every frozen mode, including the P6.10 and single
    # controls. Exclude live play and keep host intervals separate from GPU time.
    once("Ok(match self.find_scene(f, frame, blocks, blended, before) {", """let p61_find=p4_index().map(|pos|(pos,Instant::now()));
        let p61_found=self.find_scene(f, frame, blocks, blended, before);
        if let Some(((block,draw),at))=p61_find {
            let ns=at.elapsed().as_nanos();
            crate::p66_emit!("[p61-find] block={block} draw={draw} worker={} game_frame={} ns={ns}",self.gpu.p2_worker as u8,frame.number);
        }
        Ok(match p61_found {""")
    once('mark("traced", None);','mark("traced", None);\n        let p61_commands=p4_index().map(|pos|(pos,Instant::now()));')
    key="        if !peeks.is_empty() {\n            if !open {"
    once(key,"""        if let Some(((block,draw),at))=p61_commands {
            let ns=at.elapsed().as_nanos();
            crate::p66_emit!("[p61-commands] block={block} draw={draw} worker={} game_frame={} ns={ns}",self.gpu.p2_worker as u8,frame.number);
        }
"""+key)
    return text+"""
static P61_STAGE:std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(255);
fn p61_stage(v:Option<u8>) {
    P61_STAGE.store(v.unwrap_or(255),std::sync::atomic::Ordering::Release);
}
fn p61_mode()->u8 {
    static LIVE:std::sync::OnceLock<u8> = std::sync::OnceLock::new();
    let value=P61_STAGE.load(std::sync::atomic::Ordering::Acquire);
    if value!=255 {return value;}
    *LIVE.get_or_init(|| {
        let on=|key| u8::from(std::env::var(key).as_deref()==Ok("1"));
        on("SB4_P61_SCENE") | (on("SB4_P61_RASTER")<<1)
    })
}
pub(crate) fn p61_scene()->bool { p61_mode()&1!=0 && crate::p3_bridge::enabled() }
pub(crate) fn p61_raster()->bool { p61_mode()&2!=0 && crate::p3_bridge::enabled() }
"""

def patch(tree):
    file=tree/"crates/render/src/renderer.rs"
    if not file.resolve().is_relative_to(HERE.parents[1]/"build/p61"):
        raise ValueError("unexpected build root")
    file.write_text(transform(file.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")

