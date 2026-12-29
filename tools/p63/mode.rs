
// The switch and fixed row cut only change with both devices drained.
// Zero denotes live settings. A nonzero value is a frozen stage override.
static P63_STAGE: std::sync::atomic::AtomicU32=std::sync::atomic::AtomicU32::new(0);
const P63_DUAL:u32=1<<8;
const P63_EARLY:u32=1<<9;
pub(crate) fn p62_requested()->bool {
    static ENABLED: std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    *ENABLED.get_or_init(||std::env::var("SB4_P62").as_deref()==Ok("1"))
}
pub(crate) fn p63_requested()->bool {
    static ENABLED: std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    *ENABLED.get_or_init(||p62_requested() && std::env::var("SB4_P63").as_deref()==Ok("1"))
}
pub(crate) fn p62_enabled()->bool {
    let v=P63_STAGE.load(std::sync::atomic::Ordering::Acquire);
    p62_requested() && (v==0 || v & P63_DUAL != 0)
}
pub(crate) fn p63_enabled()->bool {
    let v=P63_STAGE.load(std::sync::atomic::Ordering::Acquire);
    p63_requested() && (v==0 || v & P63_EARLY != 0)
}
pub(crate) fn p63_split()->Option<u32> {
    let pct=P63_STAGE.load(std::sync::atomic::Ordering::Acquire) & 255;
    (pct!=0).then_some(pct)
}
fn p63_stage(stage:Option<(u32,bool,bool)>) {
    let v=stage.map_or(0,|(pct,dual,early)|{
        assert!((1..=99).contains(&pct) && (!early || dual));
        pct | (u32::from(dual)*P63_DUAL) | (u32::from(early)*P63_EARLY)
    });
    P63_STAGE.store(v,std::sync::atomic::Ordering::Release);
}
