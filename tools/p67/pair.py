"""Optional read-only pairing prefetch, applied after P6.7 pacing."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(src, before, after):
    if src.count(before)!=1:
        raise ValueError(f"P67 pair anchor {before[:80]}")
    return src.replace(before,after)


def window(s):
    s=once(s,"    frames: Receiver<Frame>,","""    frames: Receiver<P67Message>,
    p67_pair: Option<P67Prefetch>,""")
    s=once(s,"    let (tx, rx) = sync_channel::<Frame>(QUEUE);","""    let (tx, rx) = sync_channel::<P67Message>(QUEUE);
    let (p67_pair, p67_hint) = P67Prefetch::new();""")
    s=once(s,"        frames: rx,","        frames: rx,\n        p67_pair,")
    s=once(s,"        let sent = tx.send(frame).is_ok();","""        let (message, hint) = if p67_hint.is_some() {
            let shared = Arc::new(frame);
            let hint = Arc::downgrade(&shared);
            (P67Message::Shared(shared),Some(hint))
        } else { (P67Message::Plain(frame),None) };
        let sent = tx.send(message).is_ok();""")
    s=once(s,"        handover.end(shown);","""        handover.end(shown);
        if sent && let (Some(tx),Some(hint)) = (&p67_hint,hint) {
            let _ = tx.try_send(hint);
        }""")
    s=once(s,"                        let received = Instant::now();","""                        let received = Instant::now();
                        let frame = frame.arc();""")
    s=once(s,"                        (Arc::new(frame), start, received, None)","                        (frame, start, received, None)")
    anchor="            let pairing = pace.shown_frame.as_ref().map(|before| pace.pairer.take(before, &frame).unwrap_or_else(|| Pairing::new(before, &frame, camera.as_ref())));"
    s=once(s,anchor,"""            let pair_log = p67_pair_log();
            let pair_start = pair_log.then(Instant::now);
            let mut source = "none";
            let mut prefetch_us = 0u64;
            let eligible = pace.behind && pace.interpolate && pace.traced_shown==Some(1)
                && !pace.fast && pace.fixed.is_none() && !self.in_vr && whole
                && self.menu.still_since.is_none() && !self.menu.menu.is_open()
                && self.menu.settings.graphics.upscaler==sb4_settings::Upscaler::Off
                && self.menu.settings.graphics.frame_generation==sb4_settings::FrameGeneration::Off;
            let pairing = pace.shown_frame.as_ref().map(|before| {
                if let Some(p) = pace.pairer.take(before, &frame) {
                    source = "upstream";
                    return p;
                }
                if eligible && let Some(s) = self.p67_pair.as_mut()
                    && let Some(r) = s.ready(before,&frame,camera) {
                    source = "ahead";
                    prefetch_us = r.cost;
                    return r.pairing;
                }
                source = "sync";
                Pairing::new(before, &frame, camera.as_ref())
            });
            let pairing_us = pair_start.map_or(0, |t|t.elapsed().as_micros());
            let motion_start = pair_log.then(Instant::now);""")
    anchor="            pace.came_camera = camera_before(&pairing);"
    s=once(s,anchor,anchor+"""
            if eligible && let Some(s) = self.p67_pair.as_mut() {
                s.prepare(&frame,pace.came_camera);
            }""")
    anchor="                    self.renderer.set_motion(Some(&mut pace.motion_blocks), reset);"
    start=s.index("    fn draw_as_it_came(")
    s=s[:start]+once(s[start:],anchor,anchor+"""
                    if let Some(t) = motion_start {
                        let us = t.elapsed().as_micros();
                        let line = format!("[p67-pair] game_frame={} source={source} pair_us={pairing_us} motion_us={us} prefetch_us={prefetch_us} eligible={} enabled={} reset={}",
                            frame.number, eligible as u8, self.p67_pair.is_some() as u8, reset as u8);
                        eprintln!("{line}");
                    }""")
    anchor="            if let Err(e) = result {"
    start=s.index("    fn draw_as_it_came(")
    end=s.index("    fn draw_again(",start)
    body=once(s[start:end],anchor,"""            if let Some(s) = self.p67_pair.as_ref() { s.close_offer(); }
"""+anchor)
    return s[:start]+body+s[end:]+"\n"+(HERE/"pair.rs").read_text(encoding="utf-8")


def renderer(s):
    anchor="        worker.motion_before.clone_from(&self.motion_before);"
    return once(s,anchor,"""        let pair_clock = crate::window::p67_pair_log().then(Instant::now);
        worker.motion_before.clone_from(&self.motion_before);
        if let Some(at) = pair_clock {
            let cost = at.elapsed().as_micros();
            let line = format!("[p67-motion-copy] game_frame={} draw={} blocks={} copy_us={cost}",
                frame.number,self.p2_draws+1,self.motion_before.as_ref().map_or(0,Vec::len));
            eprintln!("{line}");
        }""")


def interpolate(s):
    return s+"""

// Exact bit equality, including the sign of a floating point zero.
pub(crate) fn p67_camera(a: Option<Motion>, b: Option<Motion>) -> bool {
    let bits = |m:Motion| m.0.map(|row|row.map(f64::to_bits));
    a.map(bits) == b.map(bits)
}
"""


def patch(tree: Path):
    render = tree.resolve()/"crates/render/src"
    if not render.resolve().is_relative_to((HERE.parents[1]/"build/p67").resolve()):
        raise ValueError("P67 pair needs a private P67 tree")
    files = {}
    for name,fn in [("window/mod.rs",window),("renderer.rs",renderer),("interpolate.rs",interpolate)]:
        file=render/name
        if not file.resolve().is_relative_to(render.resolve()):
            raise ValueError("P67 unexpected target")
        files[file]=fn(file.read_text(encoding="utf-8"))
    for file,text in files.items():
        file.write_text(text,encoding="utf-8",newline="\n")
