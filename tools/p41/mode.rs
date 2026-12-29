// The suite changes this only after draining both devices. All rendering
// submissions for the pair originate on the same thread.
thread_local! {
    static P41_MODE: std::cell::Cell<Option<u32>> = const { std::cell::Cell::new(None) };
}
pub(crate) fn p41_requested() -> u32 {
    static MODE: std::sync::OnceLock<u32> = std::sync::OnceLock::new();
    *MODE.get_or_init(|| match std::env::var("SB4_P41_MODE").as_deref() {
        Err(_) | Ok("serial") => 0,
        Ok("primary") => 1,
        Ok("both") => 2,
        Ok(other) => panic!("invalid SB4_P41_MODE: {other}"),
    })
}
pub(crate) fn p41_override(mode: Option<u32>) {
    assert!(mode.is_none_or(|m| m <= 2));
    P41_MODE.with(|v| v.set(mode))
}
pub(crate) fn p41_mode() -> u32 {
    P41_MODE.with(|v| v.get()).unwrap_or_else(p41_requested)
}
