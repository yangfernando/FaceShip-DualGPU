// The original bounded FIFO remains the only owner of queued frames. The
// optional prefetch thread receives a weak hint after the ordinary handover.
enum P67Message {
    Plain(Frame),
    Shared(Arc<Frame>),
}
impl P67Message {
    fn arc(self) -> Arc<Frame> {
        match self {
            Self::Plain(frame) => Arc::new(frame),
            Self::Shared(frame) => frame,
        }
    }
}

type P67Weak = std::sync::Weak<Frame>;
type P67Hint = std::sync::mpsc::SyncSender<P67Weak>;

struct P67Offer {
    before: P67Weak,
    camera: Option<Motion>,
    done: std::sync::mpsc::SyncSender<P67Matched>,
}

struct P67Matched {
    before: P67Weak,
    next: P67Weak,
    camera: Option<Motion>,
    pairing: Pairing,
    cost: u64,
}

impl P67Matched {
    fn matches(&self, before: &Arc<Frame>, next: &Arc<Frame>, camera: Option<Motion>) -> bool {
        self.before.ptr_eq(&Arc::downgrade(before))
            && self.next.ptr_eq(&Arc::downgrade(next))
            && crate::interpolate::p67_camera(self.camera, camera)
    }
}

#[derive(Default)]
struct P67Prefetch {
    offer: Arc<std::sync::Mutex<Option<P67Offer>>>,
    result: Option<Receiver<P67Matched>>,
}

fn p67_pairing_enabled() -> bool {
    static VALUE: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *VALUE.get_or_init(|| std::env::var("SB4_P67_PAIR").as_deref()==Ok("1")
        && !p67_config().frozen && p67_config().native && crate::p3_bridge::enabled())
}

pub(crate) fn p67_pair_log() -> bool {
    static VALUE: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *VALUE.get_or_init(|| std::env::var("SB4_P67_PAIR_LOG").as_deref()==Ok("1") || p67_config().detailed)
}

impl P67Prefetch {
    fn new() -> (Option<Self>,Option<P67Hint>) {
        if !p67_pairing_enabled() { return (None,None); }
        let state = Self::default();
        let offer = state.offer.clone();
        let (send, hints) = sync_channel::<P67Weak>(1);
        let worker = std::thread::Builder::new().name("native-pair".into()).spawn(move || {
            for next in hints {
                let Some(b) = next.upgrade() else {continue};
                let Some(job) = offer.try_lock().ok().and_then(|mut slot| slot.take()) else {continue};
                let Some(a) = job.before.upgrade() else {continue};
                if a.number == 0 || a.number.checked_add(1) != Some(b.number) {continue;}
                let start = Instant::now();
                let pairing = Pairing::new(&a,&b,job.camera.as_ref());
                let cost = start.elapsed().as_micros() as u64;
                drop((a,b));
                let _ = job.done.try_send(P67Matched {
                    before:job.before, next, camera:job.camera, pairing, cost,
                });
            }
        });
        if worker.is_err() { return (None,None); }
        (Some(state),Some(send))
    }

    fn prepare(&mut self, frame:&Arc<Frame>, camera:Option<Motion>) {
        self.result = None;
        if let Ok(mut slot) = self.offer.try_lock() {
            let (done,result) = sync_channel(1);
            *slot = Some(P67Offer {before:Arc::downgrade(frame), camera, done});
            self.result = Some(result);
        }
    }

    fn close_offer(&self) {
        // Only speculate while the previous picture is being rendered.
        if let Ok(mut slot) = self.offer.try_lock() { *slot = None; }
    }

    fn ready(&mut self, before:&Arc<Frame>, next:&Arc<Frame>, camera:Option<Motion>) -> Option<P67Matched> {
        let ready = self.result.take()?.try_recv().ok()?;
        ready.matches(before,next,camera).then_some(ready)
    }
}

#[cfg(test)]
mod p67_pair_tests {
    use super::*;

    #[test]
    fn exact_frame_identity_only() {
        let a = Arc::new(Frame::default());
        let b = Arc::new(Frame::default());
        let s = P67Matched {before:Arc::downgrade(&a), next:Arc::downgrade(&b),
            camera:None,pairing:Pairing::new(&a,&b,None),cost:0};
        assert!(s.matches(&a,&b,None));
        assert!(!s.matches(&b,&a,None));
        assert!(!s.matches(&a,&Arc::new(Frame::default()),None));
        let mut p = P67Prefetch::default();
        p.prepare(&a,None);
        assert!(p.ready(&a,&b,None).is_none());
        p.close_offer();
        assert!(p.offer.lock().unwrap().is_none());
    }
}
