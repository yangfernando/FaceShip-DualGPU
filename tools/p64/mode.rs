
// Separate the live preference from the frozen benchmark. Stage transitions
// are permitted only after both devices' timed submissions have retired.
const P64_LIVE:u32=0;
const P64_FIXED:u32=1;
const P64_LEGACY:u32=2;
const P64_ADAPTIVE:u32=3;
static P64_STAGE:std::sync::atomic::AtomicU32=std::sync::atomic::AtomicU32::new(P64_LIVE);

pub(crate) fn p64_adaptive()->bool {
    static LIVE:std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    match P64_STAGE.load(std::sync::atomic::Ordering::Acquire) {
        P64_LIVE=>*LIVE.get_or_init(||std::env::var("SB4_ADAPTIVE").as_deref()==Ok("1")),
        P64_FIXED=>false,
        _=>true,
    }
}
pub(crate) fn p64_enabled()->bool {
    static LIVE:std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    match P64_STAGE.load(std::sync::atomic::Ordering::Acquire) {
        P64_LIVE=>*LIVE.get_or_init(||p64_adaptive() && p63_requested()
                          && std::env::var("SB4_P64").as_deref()==Ok("1")),
        P64_ADAPTIVE=>true,
        _=>false,
    }
}
fn p64_stage(mode:u32) {
    crate::p3_bridge::p64_reset();
    P64_STAGE.store(mode,std::sync::atomic::Ordering::Release);
}
