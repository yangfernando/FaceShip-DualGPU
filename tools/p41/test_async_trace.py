"""Patch-structure regression checks on temporary copies. No Vulkan execution."""
from pathlib import Path
import shutil
import tempfile
import unittest

import async_trace


ROOT = Path(__file__).resolve().parents[2]
SRC = Path("crates/render/src")


class AsyncTrace(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.tree = Path(private.name)
        src = self.tree / SRC
        src.mkdir(parents=True)
        for file in ("trace.rs", "gpu.rs"):
            shutil.copyfile(ROOT / "build/p4/src" / SRC / file, src / file)
        async_trace.patch(self.tree)
        self.gpu = (src / "gpu.rs").read_text(encoding="utf-8")
        self.trace = (src / "trace.rs").read_text(encoding="utf-8")

    def test_device_queues_and_clock_extension(self):
        anchors = ["let p41_family = if p2_mirror && crate::p3_bridge::enabled()",
                   "let family = p41_copy_family(&families, queue_family)?",
                   "beside.push((family, 0))", "plan_queues(&families, queue_family",
                   "device_exts.push(ash::ext::calibrated_timestamps::NAME.as_ptr());",
                   "instance.create_device(physical, &info", "device.get_device_queue(family, 0)"]
        positions = [self.gpu.index(key) for key in anchors]
        self.assertEqual(sorted(positions), positions)
        self.assertIn("!has(ash::ext::calibrated_timestamps::NAME)", self.gpu)
        self.assertIn("c.queue_flags.intersects(flags)", self.gpu)
        self.assertIn("!= (1, 1, 1)", self.gpu)

    def test_only_bounce_outputs_can_be_concurrent(self):
        self.assertIn("if transfer && let Some((_, family, _)) = self.p41_copy", self.gpu)
        self.assertIn("info.sharing_mode(vk::SharingMode::CONCURRENT).queue_family_indices(&indices)", self.gpu)
        self.assertIn("self.p41_images(gpu, alloc, sizes, false)", self.trace)
        self.assertIn("self.p41_target(gpu, alloc, extent, false)", self.trace)
        self.assertIn("light && matches!(index, 1 | 2)", self.trace)
        self.assertIn("let [direct, around, specular,", self.trace)
        self.assertEqual(self.trace.count("self.p41_images(gpu, alloc,"), 2)

    def test_primary_uses_continuation_after_prefix(self):
        anchors = ["rb.copy(d, cmd, targets, split, Some", "d.cmd_clear_color_image(cmd, image, vk::ImageLayout::GENERAL,",
                   "let local = bridge::p41_primary(gpu, f, key, cmd)?",
                   "bridge::p41_stamp(gpu, f, key, local, 0, true)", "dispatch_band(local, master_lo, master_hi)",
                   "bridge::p41_stamp(gpu, f, key, local, 0, false)", "clock.mark(d, local, f, 1)",
                   "bridge::merge(gpu, f, received, local, planes)", "clock.mark(d, p3_cmd, f, 2)",
                   "rb.copy(d, p3_cmd, targets, split, None)", "let cmd = p3_cmd;", "self.denoise(gpu, cmd, f,"]
        block = self.trace.split("if n == 2 && p3_active {", 1)[1]
        positions = [block.index(key) for key in anchors]
        self.assertEqual(sorted(positions), positions)
        between = block[positions[2]:positions[7]]
        self.assertNotIn("memory_barrier(", between)
        self.assertNotIn("dispatch_band(cmd,", between)

    def test_worker_stamps_each_band_before_export(self):
        anchors = ["d.cmd_bind_pipeline(cb", "d.cmd_bind_descriptor_sets(cb", "d.cmd_push_constants(cb",
                   "d.cmd_dispatch(cb", "bridge::p41_stamp(gpu, f, key, p3_cmd, i, true)",
                   "dispatch_band(p3_cmd, lo, hi)", "bridge::p41_stamp(gpu, f, key, p3_cmd, i, false)",
                   "p3_cmd = bridge::export"]
        block = self.trace.split("if n == 2 && p3_active {", 1)[1]
        positions = [block.index(key) for key in anchors]
        self.assertEqual(sorted(positions), positions)

    def test_no_repatch(self):
        with self.assertRaises(ValueError):
            async_trace.patch(self.tree)


if __name__ == "__main__":
    unittest.main()
