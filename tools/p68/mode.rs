
// Changed only at drained benchmark boundaries. Live policy is immutable.
static P68_STAGE: std::sync::atomic::AtomicU8 = std::sync::atomic::AtomicU8::new(255);
fn p68_stage(mask: Option<u8>) {
    P68_STAGE.store(mask.unwrap_or(255), std::sync::atomic::Ordering::Release);
}
fn p68_flags() -> u8 {
    static LIVE: std::sync::OnceLock<u8> = std::sync::OnceLock::new();
    let mask=P68_STAGE.load(std::sync::atomic::Ordering::Acquire);
    if mask != 255 { return mask; }
    *LIVE.get_or_init(|| {
        let enabled=|name| u8::from(std::env::var(name).as_deref()==Ok("1"));
        enabled("SB4_P68_BALANCE") | (enabled("SB4_P68_BANDS") << 1)
    })
}
pub(crate) fn p68_balance() -> bool { p68_flags() & 1 != 0 && p64_enabled() && p67_requested() }
pub(crate) fn p68_bands() -> bool { p68_flags() & 2 != 0 && p64_enabled() && p67_requested() }
