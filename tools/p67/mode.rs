
// Low byte: direct bands. Bits 8 and 9: probe grouping and opaque-ray specialization.
// Only the benchmark writes the override, after the device pair drains.
static P67_STAGE:std::sync::atomic::AtomicU32=std::sync::atomic::AtomicU32::new(0);
pub(crate) fn p67_requested()->bool {
    static REQUESTED:std::sync::OnceLock<bool>=std::sync::OnceLock::new();
    *REQUESTED.get_or_init(||p62_requested() && std::env::var("SB4_P67").as_deref()==Ok("1"))
}
fn p67_options()->u32 {
    static LIVE:std::sync::OnceLock<u32>=std::sync::OnceLock::new();
    let v=P67_STAGE.load(std::sync::atomic::Ordering::Acquire);
    if v!=0 {return v;}
    *LIVE.get_or_init(|| {
        let z=std::env::var("SB4_P67_SECONDARY").ok().and_then(|v|v.parse::<u32>().ok()).unwrap_or(1);
        let opaque=std::env::var("SB4_P67_OPAQUE").as_deref()==Ok("1");
        let n=std::env::var("SB4_P67_SEGMENTS").ok().and_then(|v|v.parse::<u32>().ok()).unwrap_or(1);
        let c=std::env::var("SB4_P67_COMPACT").as_deref()==Ok("1");
        n | (u32::from(c)<<8) | (u32::from(opaque)<<9) | (z<<16)
    })
}
pub(crate) fn p67_segments()->u32 { p67_options() & 255 }
pub(crate) fn p67_compact()->bool { p67_options() & 256 != 0 }
pub(crate) fn p67_secondary()->u32 { p67_options()>>16 }
pub(crate) fn p67_opaque()->bool { p67_options() & 512 != 0 }
fn p67_stage(stage:Option<(u32,bool,u32,bool)>) {
    let v=stage.map_or(0,|(n,c,z,opaque)|{
        assert!(matches!(n,1|2|4|8|16));
        n | (u32::from(c)<<8) | (u32::from(opaque)<<9) | (z<<16)
    });
    P67_STAGE.store(v,std::sync::atomic::Ordering::Release);
}
