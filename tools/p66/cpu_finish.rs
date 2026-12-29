        if game {
            self.p66_draws += 1;
            self.p66_traces += u64::from(self.p2_recorded);
            if !p66 {
                self.p66_calibration_due = 0;
            } else {
                let traced = self.p2_recorded;
                let trace = if traced { self.p66_traces } else { 0 };
                let reused = !traced && self.traced_views.is_some();
                if traced && trace >= self.p66_calibration_due {
                    p66_clock(&self.gpu, trace);
                    self.p66_calibration_due = trace + 120;
                }
                let exit = p66_tick();
                eprintln!(
                    "[p66-cpu] worker={} pci={} draw={} game_frame={} picture={} slot={f} trace_frame={trace} traced={} reused={} show={} acquired={} shown={} first={} waited_before_us={} entered_us={p66_entered} fence_begin_us={p66_fence_begin} fence_end_us={p66_fence_end} cleanup_end_us={p66_cleanup} textures_begin_us={p66_textures_begin} textures_end_us={p66_textures_end} geometry_end_us={p66_geometry_end} resources_end_us={p66_resources_end} acquire_begin_us={p66_acquire_begin} acquire_end_us={p66_acquire_end} worker_begin_us={p66_worker_begin} worker_end_us={p66_worker_end} trace_begin_us={p66_trace_begin} trace_end_us={p66_trace_end} recorded_us={p66_recorded} submit_begin_us={p66_submit_begin} submit_end_us={p66_submit_end} present_begin_us={p66_present_begin} present_end_us={p66_present_end} presented_us={p66_presented} copy_begin_us={p66_copy_begin} copy_end_us={p66_copy_end} exit_us={exit} drained_us={} commands={} uploads={} geometry_uploads={} offscreen={} reads={}",
                    self.gpu.p2_worker as u8, self.gpu.p2_pci, self.p66_draws, frame.number,
                    frame.picture, traced as u8, reused as u8, show as u8, target.is_some() as u8,
                    p66_shown as u8, first_time as u8, waited_before.as_micros(), drained.as_micros(),
                    frame.commands.len(), frame.uploads.len(), frame.geometry_uploads.len(),
                    offscreen as u8, p66_reads,
                );
            }
        }
