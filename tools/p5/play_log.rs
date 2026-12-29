// Shared monotonic clock for the guest main-loop hook and successful host
// presents. Do not equate render snapshots, native interpolation and DLSS-G.
pub(crate) fn p5_logging() -> bool {
    static LOG: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *LOG.get_or_init(|| std::env::var("SB4_P5_LOG").as_deref()==Ok("1"))
}

pub(crate) fn p5_dlss_debug() -> bool {
    static DEBUG: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *DEBUG.get_or_init(|| std::env::var("SB4_P5_DLSS_DEBUG").as_deref()==Ok("1"))
}

#[cfg(windows)]
static P5_HWND: std::sync::OnceLock<usize> = std::sync::OnceLock::new();

#[cfg(windows)]
pub(crate) fn p5_window(hwnd:windows_sys::Win32::Foundation::HWND, background:bool) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{GetForegroundWindow,GetWindowThreadProcessId,IsWindowVisible,IsIconic,SetForegroundWindow};
    if !p5_logging() || hwnd.is_null() {return;}
    let mut pid=0;
    unsafe {
        GetWindowThreadProcessId(hwnd,&mut pid);
        if pid!=std::process::id() || P5_HWND.set(hwnd as usize).is_err(){return;}
        let prior=GetForegroundWindow()==hwnd;
        let attempted=!background && !prior && IsWindowVisible(hwnd)!=0 && IsIconic(hwnd)==0;
        let accepted=attempted && SetForegroundWindow(hwnd)!=0;
        let foreground=GetForegroundWindow()==hwnd;
        eprintln!("[p5-focus-request] background={} prior={} attempted={} accepted={} foreground={}",
            background as u8, prior as u8, attempted as u8, accepted as u8, foreground as u8);
    }
}

#[cfg(windows)]
pub(crate) fn p5_focus(seq:u64) {
    use windows_sys::Win32::UI::WindowsAndMessaging::{GetForegroundWindow,IsWindowVisible,IsIconic,IsChild};
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::GetFocus;
    use std::sync::atomic::{AtomicU8,Ordering};
    static LAST:AtomicU8=AtomicU8::new(255);
    let Some(&address)=P5_HWND.get() else{return};
    let hwnd=address as windows_sys::Win32::Foundation::HWND;
    unsafe {
        let own=GetForegroundWindow()==hwnd;
        let visible=IsWindowVisible(hwnd)!=0;
        let iconic=IsIconic(hwnd)!=0;
        let focused=GetFocus();
        let focus=focused==hwnd || (!focused.is_null() && IsChild(hwnd,focused)!=0);
        let bits=(own as u8) | ((visible as u8)<<1) | ((iconic as u8)<<2) | ((focus as u8)<<3);
        if LAST.swap(bits,Ordering::Relaxed)==bits && !p5_dlss_debug() {return;}
        eprintln!("[p5-focus] seq={seq} us={} foreground={} focus={} visible={} minimized={}",
            sb4_perf::now_us(),own as u8,focus as u8,visible as u8,iconic as u8);
    }
}

#[doc(hidden)]
pub fn p5_logic() {
    if p5_logging() {
        static TICKS: std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(0);
        let seq=TICKS.fetch_add(1,std::sync::atomic::Ordering::Relaxed)+1;
        eprintln!("[p5-logic] seq={seq} us={}",sb4_perf::now_us());
    }
}

pub(crate) fn p5_refresh(current:Option<u32>,native:bool)->u32 {
    static OVERRIDE:std::sync::OnceLock<Option<u32>>=std::sync::OnceLock::new();
    let monitor=current.unwrap_or(60).clamp(60,1000);
    if !native {return monitor;}
    let hz=OVERRIDE.get_or_init(||std::env::var("SB4_P5_NATIVE_HZ").ok()
        .and_then(|v|v.parse::<u32>().ok()).filter(|v|(61..=1000).contains(v)));
    hz.unwrap_or(monitor)
}
