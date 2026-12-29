// P6.1.1: synchronize the worker render target to the primary's exact scale
// and extent on both native and upscaled paths after window or quality changes.
fn p611_valid_target(scale: [f32; 2], extent: vk::Extent2D) -> bool {
    scale.iter().all(|v| v.is_finite() && *v >= MIN_SCALE)
        && extent.width > 0
        && extent.height > 0
        && extent == efb_extent(scale)
}

impl Renderer {
    fn p611_sync_efb(&mut self, scale: [f32; 2], extent: vk::Extent2D) -> Result<()> {
        if !self.gpu.p2_worker {
            return Err("P6.1.1 worker sync called on primary".into());
        }
        if !p611_valid_target(scale, extent) {
            return Err("P6.1.1 invalid primary render target scale or extent".into());
        }
        if extent.width > self.gpu.limits.max_image_dimension2_d
            || extent.height > self.gpu.limits.max_image_dimension2_d
        {
            return Err("P6.1.1 primary render target exceeds worker image limits".into());
        }
        for image in self.motion.take().iter().flat_map(MotionTargets::images) {
            self.gpu.destroy_image(&mut self.alloc, image);
        }
        if let Some(tracer) = &mut self.tracer {
            tracer.release(&self.gpu, &mut self.alloc);
        }
        self.traced_views = None;
        self.count_shown_anew();
        let d = self.gpu.device.clone();
        // Match the primary's exact extent. Never silently downscale only one GPU.
        let (color, depth, resolved) =
            match create_efb(&self.gpu, &mut self.alloc, self.color.format(), extent, self.samples) {
                Ok(made) => {
                    self.destroy_efb();
                    made
                }
                Err(_) => {
                    self.destroy_efb();
                    create_efb(&self.gpu, &mut self.alloc, self.color.format(), extent, self.samples)?
                }
            };
        (self.efb_color, self.efb_depth, self.efb_resolved) = (color, depth, resolved);
        self.efb_gone = false;
        self.epoch += 1;
        let (color, depth) = (&self.efb_color, &self.efb_depth);
        Self::one_off(&self.gpu, self.setup_cmd, |cmd| Self::record_ready_efb(&d, cmd, color, depth))?;
        (self.efb_scale, self.efb_asked) = (scale, extent);
        Ok(())
    }
}

#[cfg(test)]
mod p611_resize_tests {
    use super::*;

    #[test]
    fn exact_target_covers_native_maximized_and_arbitrary_windows() {
        let max_image = 16384;
        let aspect = 16.0 / 9.0;
        let windows = [
            (1920, 1080),
            (3840, 2160),
            (3840, 2054), // 4K maximized client area (rounded-up letterbox width)
            (3840, 2050), // 4K maximized client area (rounded-down letterbox width)
            (3840, 2080),
            (2560, 1369),
            (1333, 749),
            (800, 900),
            (320, 240),
            (160, 132),
        ];
        for (ww, wh) in windows {
            let (x0, y0, x1, y1) = letterbox(ww, wh, aspect);
            let (w, h) = ((x1 - x0).max(1) as u32, (y1 - y0).max(1) as u32);
            for (internal, whole) in [
                (2160.0 / h as f32, false),
                (1080.0 / h as f32, false),
                (1.0, false),
                (1.25, false),
                (0.75, false),
                (1.0 / 1.5, true),
                (1.0 / 2.0, true),
            ] {
                let scale = efb_scale(w, h, internal, whole, max_image);
                let extent = efb_extent(scale);
                assert!(p611_valid_target(scale, extent), "window={ww}x{wh} scale={scale:?} extent={extent:?}");
            }
        }
        // Confirm why rounding to integer pixels fails for maximized 4K native windows:
        // 3840x2054 letterboxes to 3652x2054, giving fractional drawn width 3840.467 -> extent 3841.
        let (x0, y0, x1, y1) = letterbox(3840, 2054, aspect);
        let (w, h) = ((x1 - x0) as u32, (y1 - y0) as u32);
        let primary_scale = efb_scale(w, h, 2160.0 / h as f32, false, max_image);
        let primary_extent = efb_extent(primary_scale);
        let rounded_w = (EFB_WIDTH as f32 * primary_scale[0]).round() as u32;
        let rounded_h = (PICTURE_LINES as f32 * primary_scale[1]).round() as u32;
        let rounded_scale = efb_scale(rounded_w, rounded_h, 1.0, false, max_image);
        assert_ne!(rounded_scale, primary_scale);
        assert_ne!(efb_extent(rounded_scale), primary_extent);
        assert!(p611_valid_target(primary_scale, primary_extent));
    }

    #[test]
    fn rejects_invalid_or_mismatched_targets() {
        let valid_scale = efb_scale(3840, 2160, 1.0, false, 16384);
        let valid_extent = efb_extent(valid_scale);
        assert!(p611_valid_target(valid_scale, valid_extent));
        assert!(!p611_valid_target([f32::NAN, 1.0], valid_extent));
        assert!(!p611_valid_target([1.0, f32::INFINITY], valid_extent));
        assert!(!p611_valid_target([0.0, 1.0], valid_extent));
        assert!(!p611_valid_target(valid_scale, vk::Extent2D { width: valid_extent.width + 1, ..valid_extent }));
        assert!(!p611_valid_target(valid_scale, vk::Extent2D { width: 0, height: valid_extent.height }));
    }
}
