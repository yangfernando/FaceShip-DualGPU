// CPU-side resource stream signature. Includes versions written by GPU copy commands
// but not the contents of the resulting GPU images, which require a separate check.
fn p2_resource_batch(previous: u64, frame: &Frame) -> u64 {
    use std::hash::{Hash, Hasher};
    let mut h = std::collections::hash_map::DefaultHasher::new();
    (previous,frame.number,frame.picture,frame.uploads.len(),frame.geometry_uploads.len()).hash(&mut h);
    frame.evictions.hash(&mut h);
    frame.geometry_evictions.hash(&mut h);
    for t in &frame.uploads {
        (t.id,t.width,t.height,t.levels,t.content,&t.rgba).hash(&mut h);
    }
    for g in &frame.geometry_uploads {
        (g.id,&g.vertices,&g.indices).hash(&mut h);
    }
    for (index,cmd) in frame.commands.iter().enumerate() {
        if let Command::CopyToTexture(t) = cmd {
            (index,t.id,t.format,t.width,t.height).hash(&mut h);
        }
    }
    h.finish()
}

impl Renderer {
    pub fn new(
        window: crate::gpu::NativeWindow, size: (u32,u32), validation: bool,
        settings: Settings, overlay: Overlay, host: Option<&dyn crate::gpu::VulkanHost>,
    ) -> Result<Renderer> {
        let mirror = std::env::var("SB4_P2_MIRROR").as_deref()==Ok("1");
        if !mirror {
            return Self::p2_device(window,size,validation,settings,overlay,host,false,false);
        }
        if host.is_some() || !settings.path_tracing.on || settings.hdr
            || settings.upscaler != sb4_settings::Upscaler::Off
            || settings.frame_generation != sb4_settings::FrameGeneration::Off {
            return Err("P2 mirror needs a non-VR SDR path-traced run without upscaling or frame generation".into());
        }
        let mut local = settings.clone();
        local.cache_dir = None;
        local.frame_log = None;
        local.dump = None;
        local.reflex = sb4_settings::Reflex::Off;
        // Bring up the offscreen device before the window and its present chain.
        let quiet = Overlay::new(PathBuf::new(), sb4_settings::PerformanceOverlay::Off, None);
        let mut worker = Box::new(Self::p2_device(window,size,validation,local,quiet,None,true,true)?);
        let mut master = Self::p2_device(window,size,validation,settings,overlay,None,true,false)?;
        let (m,w) = (&master.gpu,&worker.gpu);
        if m.p2_uuid==w.p2_uuid || m.p2_pci==w.p2_pci
            || (m.p2_luid.is_some() && m.p2_luid==w.p2_luid) {
            return Err("P2 refused two aliases of one GPU".into());
        }
        if w.surface != vk::SurfaceKHR::null() || worker.swapchain.is_some() || w.presenter.is_some() {
            return Err("P2 worker must be offscreen".into());
        }
        if Arc::ptr_eq(&master.ahead,&worker.ahead) || m.device.handle()==w.device.handle() {
            return Err("P2 shared device or staging producer".into());
        }
        eprintln!("[p2-mirror] primary_device={:?} queue={:?} worker_device={:?} queue={:?} staging=separate",
            m.device.handle(),m.queue,w.device.handle(),w.queue);
        if master.efb_extent()!=worker.efb_extent() || !master.tracing_wanted() || !worker.tracing_wanted() {
            return Err("P2 requires matching EFB sizes and hardware tracing on both devices".into());
        }
        // Kick both compilations before waiting. Propagate pipeline errors instead
        // of silently falling back to rasterization on just one device.
        for r in [&mut master, &mut *worker] {
            let cache = r.tracer_cache();
            r.tracer = Some(trace::Tracer::new(&r.gpu,cache)?);
        }
        let started = Instant::now();
        for r in [&mut master, &mut *worker] {
            let tracer = r.tracer.as_mut().unwrap();
            while !tracer.ready()? {
                if started.elapsed() > Duration::from_secs(120) {
                    return Err("P2 timed out waiting for tracer pipelines".into());
                }
                std::thread::sleep(Duration::from_millis(1));
            }
        }
        eprintln!("[p2-mirror] ready master={} worker={} worker_surface=false worker_swapchain=false",
            master.gpu.p2_pci,worker.gpu.p2_pci);
        master.p2_child = Some(worker);
        Ok(master)
    }

    pub fn render_blended(&mut self, frame: &Frame, blended: Option<&dyn Blend>, show: bool) -> Result<()> {
        if self.p2_child.is_none() {
            return self.p2_draw(frame,blended,show);
        }
        // The parent consumes motion_before on entry. Snapshot it before drawing.
        let motion = self.motion_before.clone();
        let reset = self.motion_reset;
        let cut = self.trace_cut;
        let allowed = self.between_allowed;
        self.p2_recorded = false;
        if self.p2_draws < 6 { eprintln!("[p2-draw] begin draw={} game={} show={} uploads={} geometry={} commands={}",
            self.p2_draws,frame.number,show,frame.uploads.len(),frame.geometry_uploads.len(),frame.commands.len()); }
        self.p2_draw(frame,blended,show)?;
        if self.p2_draws < 6 { eprintln!("[p2-draw] primary done draw={} game={} recorded={}",self.p2_draws,frame.number,self.p2_recorded); }
        let extent = self.efb_extent();
        let worker = self.p2_child.as_mut().unwrap();
        if worker.efb_extent()!=extent || worker.settings.path_tracing!=self.settings.path_tracing {
            return Err("P2 fixed mirror settings or internal size changed".into());
        }
        worker.motion_before = motion;
        worker.motion_reset = reset;
        worker.trace_cut = cut;
        worker.between_allowed = allowed;
        worker.p2_seen = self.p2_seen;
        worker.p2_again = self.lit_again;
        worker.p2_recorded = false;
        // Hidden draws must also run to keep dynamic geometry, evictions and EFB copies current.
        // Their tracer follows the main draw's decision, not a second timing heuristic.
        worker.p2_draw(frame,blended,show)?;
        if self.p2_draws < 6 { eprintln!("[p2-draw] worker done draw={} game={} recorded={}",self.p2_draws,frame.number,worker.p2_recorded); }
        if self.p2_recorded!=worker.p2_recorded || self.p2_resources!=worker.p2_resources
            || self.trace_broken || worker.trace_broken || self.trace_failed.is_some()
            || worker.trace_failed.is_some() || self.traced_views.is_some()!=worker.traced_views.is_some() {
            return Err(format!("P2 mismatch game={} trace={}/{} resources={:016x}/{:016x}",
                frame.number,self.p2_recorded,worker.p2_recorded,self.p2_resources,worker.p2_resources));
        }
        self.p2_draws+=1;
        worker.p2_draws=self.p2_draws;
        self.p2_traces+=u64::from(self.p2_recorded);
        Ok(())
    }
}
