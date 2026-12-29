impl Renderer {
    fn p3_release_pair(&mut self, reason: &str) {
        if self.gpu.p2_worker || self.gpu.p3_bridge.is_none() {
            return;
        }
        // The current parent slot may have been reset and never submitted.
        // Never wait on it, or inspect a readback from a partially recorded draw.
        // The first detach uses fresh queue-tail fences on BOTH live devices.
        // Once they signal, it drops command pools and both imports, then the
        // shared pages. The second detach clears the worker's remaining Arc.
        crate::p3_bridge::detach(&mut self.gpu);
        eprintln!("[p3-detach] reason={reason} role=primary pci={} drained=true", self.gpu.p2_pci);
        if let Some(worker) = self.p2_child.as_mut() {
            crate::p3_bridge::detach(&mut worker.gpu);
            eprintln!("[p3-detach] reason={reason} role=worker pci={} drained=true", worker.gpu.p2_pci);
        }
    }

    pub fn new(
        window: crate::gpu::NativeWindow, size: (u32, u32), validation: bool,
        settings: Settings, overlay: Overlay, host: Option<&dyn crate::gpu::VulkanHost>,
    ) -> Result<Renderer> {
        Self::p3_init(window, size, validation, settings, overlay, host).inspect_err(|e| {
            if crate::p3_bridge::enabled() {
                eprintln!("[p3-error] startup {e}");
            }
        })
    }

    fn p3_pair(&mut self, frame: &Frame, blended: Option<&dyn Blend>, show: bool) -> Result<()> {
        let worker = self.p2_child.as_mut().ok_or("P3 missing worker")?;
        // The parent consumes these values during render_pass_now. Preserve the
        // original state even on draws used only for framebuffer copies.
        worker.motion_before.clone_from(&self.motion_before);
        worker.motion_reset = self.motion_reset;
        worker.trace_cut = self.trace_cut;
        worker.between_allowed = self.between_allowed;
        worker.p2_recorded = false;
        self.p2_recorded = false;
        self.p2_draw(frame, blended, show)?;
        self.p2_draws += 1;
        self.p2_traces += u64::from(self.p2_recorded);
        Ok(())
    }

    fn p3_worker_first(&mut self, frame: &Frame, blended: Option<&dyn Blend>, show: bool) -> Result<()> {
        let extent = self.efb_extent();
        let worker = self.p2_child.as_mut().ok_or("P3 missing worker")?;
        if worker.efb_extent() != extent || worker.settings.path_tracing != self.settings.path_tracing
            || worker.gpu.p3_bridge.is_none() || !worker.gpu.p2_worker
            || worker.p2_draws != self.p2_draws || worker.swapchain.is_some() {
            return Err("P3 worker draw, render settings, or device state diverged".into());
        }
        worker.p2_seen = self.p2_seen;
        worker.p2_again = self.lit_again;
        // The parent has recorded uploads, but has not submitted its first
        // command buffer yet. The worker now submits its sibling draw exactly once.
        worker.p2_draw(frame, blended, show)?;
        worker.p2_draws += 1;
        worker.p2_traces += u64::from(worker.p2_recorded);
        if worker.p2_resources != self.p2_resources {
            return Err(format!("P3 resource versions differ game={} primary={:016x} worker={:016x}",
                               frame.number, self.p2_resources, worker.p2_resources));
        }
        Ok(())
    }

    fn p3_check_pair(&self, game_frame: u64) -> Result<()> {
        let worker = self.p2_child.as_ref().ok_or("P3 missing worker")?;
        if self.p2_recorded != worker.p2_recorded || self.trace_broken || worker.trace_broken
            || self.trace_failed.is_some() || worker.trace_failed.is_some()
            || self.traced_views.is_some() != worker.traced_views.is_some()
            || worker.p2_draws != self.p2_draws + 1
            || worker.p2_traces != self.p2_traces + u64::from(self.p2_recorded) {
            return Err(format!("P3 tracing state diverged game={game_frame} primary={} worker={}",
                               self.p2_recorded, worker.p2_recorded));
        }
        Ok(())
    }
}
