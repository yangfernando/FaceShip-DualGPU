// The worker owns no Streamline objects. It receives only CPU-side values
// needed to generate matching first hits and bounce samples for this draw.
#[derive(Clone, Copy)]
struct P5TraceInputs {
    sampling: UpscaleNow,
    reconstruct: bool,
}

fn p5_requested(settings: &Settings) -> &'static str {
    if settings.upscaler != sb4_settings::Upscaler::Dlss {
        "off"
    } else if settings.path_tracing.on && settings.path_tracing.ray_reconstruction {
        "rr"
    } else {
        "sr"
    }
}

impl Renderer {
    fn p5_align_worker(&self, worker: &mut Renderer) -> Result<()> {
        if worker.upscale.is_some() || worker.unused_kit.is_some() || worker.streamline.is_some()
            || worker.framegen.is_some() || worker.gpu.kit_ready || worker.settings.kits.is_some()
            || worker.settings.upscaler != sb4_settings::Upscaler::Off
            || worker.settings.frame_generation != sb4_settings::FrameGeneration::Off {
            return Err("P5 worker unexpectedly owns a kit or frame generator".into());
        }
        // Fit using the primary's actual visible scene dimensions. Do not copy
        // its padded 528-line EFB size into a 456-line picture request.
        if self.settings.upscaler == sb4_settings::Upscaler::Dlss &&
            (worker.efb_scale != self.efb_scale || worker.efb_extent() != self.efb_extent()) {
            let width = (EFB_WIDTH as f32 * self.efb_scale[0]).round() as u32;
            let height = (PICTURE_LINES as f32 * self.efb_scale[1]).round() as u32;
            worker.gpu.wait_idle().map_err(vk_err("P5 wait before worker resize"))?;
            worker.settings.lines = None;
            worker.settings.scale = 1.0;
            worker.fit_efb(width, height)?;
            eprintln!("[p5-size] worker=1 pci={} width={width} height={height}", worker.gpu.p2_pci);
        }
        if worker.efb_extent() != self.efb_extent() || worker.efb_scale != self.efb_scale {
            return Err("P5 worker and primary render target scales differ".into());
        }
        Ok(())
    }
}
