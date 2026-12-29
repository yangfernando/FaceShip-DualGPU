
// Separate the live instrument switch from frozen, drained stage overrides.
// 0 = ordinary timing, 1..3 = diagnostic replays, 4 = instrumentation off.
static P66_MODE: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
pub(crate) fn p66_requested() -> bool {
    static LIVE:std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    *LIVE.get_or_init(||std::env::var("SB4_P66").as_deref()==Ok("1"))
}
pub(crate) fn p66_enabled() -> bool {
    p66_requested() && P66_MODE.load(std::sync::atomic::Ordering::Acquire)!=4
}
pub(crate) fn p66_probe() -> u32 {
    let v=P66_MODE.load(std::sync::atomic::Ordering::Acquire);
    if p66_requested() && (1..=3).contains(&v) && p4_mode()==Some(2) {v} else {0}
}
fn p66_stage(v:u32) {
    assert!(v<=4);
    P66_MODE.store(v,std::sync::atomic::Ordering::Release);
}
