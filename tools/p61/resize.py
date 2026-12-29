"""P6.1.1: synchronize worker EFB scale, extent and tracer release on native and upscaled resizes."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def transform(text):
    old = """        // Fit using the primary's actual visible scene dimensions. Do not copy
        // its padded 528-line EFB size into a 456-line picture request.
        if self.settings.upscaler == sb4_settings::Upscaler::Dlss &&
            (worker.efb_scale != self.efb_scale || worker.efb_extent() != self.efb_extent()) {
            let width = (EFB_WIDTH as f32 * self.efb_scale[0]).round() as u32;
            let height = (PICTURE_LINES as f32 * self.efb_scale[1]).round() as u32;
            worker.gpu.wait_idle().map_err(vk_err("P5 wait before worker resize"))?;
            worker.settings.lines = None;
            worker.settings.scale = 1.0;
            worker.fit_efb(width, height)?;
            crate::p66_emit!("[p5-size] worker=1 pci={} width={width} height={height}", worker.gpu.p2_pci);
        }
        if worker.efb_extent() != self.efb_extent() || worker.efb_scale != self.efb_scale {
            return Err("P5 worker and primary render target scales differ".into());
        }"""
    new = """        // Match the primary's exact scale and extent on both native and upscaled
        // paths. Avoid integer rounding drift on maximized or arbitrary windows.
        let target_scale = self.efb_scale;
        let target_extent = self.efb_extent();
        let extent_changed = worker.efb_gone || worker.efb_extent() != target_extent;
        let scale_changed = worker.efb_scale != target_scale;
        let primary_released = self.tracer.as_ref().and_then(trace::Tracer::extent).is_none();
        let worker_has_targets = worker.tracer.as_ref().and_then(trace::Tracer::extent).is_some();
        let tracer_needs_release = primary_released && worker_has_targets;
        if extent_changed || scale_changed || tracer_needs_release {
            let width = (EFB_WIDTH as f32 * target_scale[0]).round() as u32;
            let height = (PICTURE_LINES as f32 * target_scale[1]).round() as u32;
            if extent_changed {
                worker.gpu.wait_idle().map_err(vk_err("P5 wait before worker resize"))?;
                worker.settings.lines = None;
                worker.settings.scale = 1.0;
                worker.p611_sync_efb(target_scale, target_extent)?;
                crate::p66_emit!("[p5-size] worker=1 pci={} width={width} height={height} extent={}x{} scale={:.6},{:.6}",
                    worker.gpu.p2_pci, target_extent.width, target_extent.height, target_scale[0], target_scale[1]);
            } else {
                if tracer_needs_release {
                    worker.gpu.wait_idle().map_err(vk_err("P5 wait before worker tracer release"))?;
                    if let Some(tracer) = &mut worker.tracer {
                        tracer.release(&worker.gpu, &mut worker.alloc);
                    }
                    worker.traced_views = None;
                    worker.count_shown_anew();
                }
                if scale_changed {
                    if !p611_valid_target(target_scale, target_extent) {
                        return Err("P6.1.1 invalid primary render target scale or extent".into());
                    }
                    worker.efb_scale = target_scale;
                    worker.efb_asked = target_extent;
                    worker.epoch += 1;
                    crate::p66_emit!("[p5-size] worker=1 pci={} width={width} height={height} extent={}x{} scale={:.6},{:.6}",
                        worker.gpu.p2_pci, target_extent.width, target_extent.height, target_scale[0], target_scale[1]);
                }
            }
        }
        if worker.efb_gone || worker.efb_extent() != self.efb_extent() || worker.efb_scale != self.efb_scale {
            return Err("P5 worker and primary render target scales differ".into());
        }"""
    if text.count(old) != 1:
        raise ValueError("unrecognized P6.1.1 worker alignment anchor")
    return text.replace(old, new) + "\n" + (HERE / "resize.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    file = (tree / "crates/render/src/renderer.rs").resolve()
    if not file.is_relative_to((HERE.parents[1] / "build/p61").resolve()):
        raise ValueError("P6.1.1 requires its own generated source tree")
    file.write_text(transform(file.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
