"""Verify P4 hook sites in a read-only copy of P3. No Vulkan execution."""
from pathlib import Path
import shutil
import tempfile
import unittest

import telemetry


ROOT = Path(__file__).resolve().parents[2]
SRC = Path("crates/render/src")


class Telemetry(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.tree = Path(private.name)
        (self.tree / SRC).mkdir(parents=True)
        for file in ("trace.rs", "renderer.rs", "p3_bridge.rs", "p2_split_timer.rs"):
            shutil.copyfile(ROOT / "build/p3/src" / SRC / file, self.tree / SRC / file)
        telemetry.patch(self.tree)
        self.text = (self.tree / SRC / "trace.rs").read_text(encoding="utf-8")

    def test_seed_independent_of_serial(self):
        self.assertIn("frame: p4_seed,", self.text)
        self.assertIn("PHASES[(p4_seed % 4) as usize]", self.text)
        self.assertIn("trace: self.frame, game: scene.p2_game_frame", self.text)
        bridge = (self.tree / SRC / "p3_bridge.rs").read_text(encoding="utf-8")
        self.assertIn("crate::trace::p4_sample(draw)?", bridge)
        self.assertIn("None => self.trace as u32", bridge)

    def test_history_and_timing_boundaries(self):
        events = ["self.p2_retire(gpu, f)?;", "t.retire(gpu, f)?;", "self.forget();",
                  "self.openness_fresh = true;", "cmd_fill_buffer(cmd, self.openness.buffer",
                  ".start(gpu, cmd, f, index", "self.scene_pipeline);", ".mark(gpu, cmd, f, 1);",
                  "bridge::merge(gpu", "let cmd = p3_cmd;", "t.mark(gpu, cmd, f, 2);",
                  "cap.copy(gpu, cmd, targets);", "self.denoise(gpu, cmd, f,", ".mark(gpu, cmd, f, 3);"]
        record = self.text.split("    pub fn record(", 1)[1]
        at = [record.index(event) for event in events]
        self.assertEqual(at, sorted(at))
        self.assertIn("!denoise || history.is_none() || between || !scene.continued", self.text)
        self.assertIn("(flags & 1 != 0) != (draw == 0)", self.text)

    def test_single_sparse_check_and_flush(self):
        self.assertIn("!worker && block == 1 && draw == 0", self.text)
        self.assertEqual(self.text.count("self.capture = Some(P4Capture::new("), 1)
        self.assertIn("cap.slot == f", self.text)
        self.assertIn("gpu.destroy_host_buffer(&mut capture.buffer)", self.text)
        self.assertIn("d.destroy_query_pool(t.pool, None)", self.text)
        self.assertIn("t.retire(gpu, f)", self.text.split("pub fn p2_flush", 1)[1])

    def test_suite_retains_signature_but_not_dispatch_mode(self):
        helper = self.text.split("pub(crate) fn p4_stage_end", 1)[1].split("Ok(())", 1)[0]
        self.assertIn("self.p2_drain_timestamps(gpu);", helper)
        self.assertLess(helper.index("t.retire(gpu, slot)?;"), helper.index("t.last = None;"))
        self.assertNotIn("t.frozen =", helper)
        self.assertNotIn("self.frame =", helper)
        self.assertNotIn("if let Some(p2_timer) = self.p2_split_timer.as_mut()", self.text)
        self.assertIn("if p2_percent != 0 {", self.text)
        timing = (self.tree / SRC / "p2_split_timer.rs").read_text(encoding="utf-8")
        self.assertIn("p4_mode() == Some(0) { return Ok(0); }", timing)
        bridge = (self.tree / SRC / "p3_bridge.rs").read_text(encoding="utf-8")
        self.assertIn("active && crate::renderer::p4_mode().is_none_or(|mode| mode == 2)", bridge)

    def test_no_direct_patch_of_prior_stages(self):
        for name in ("stock", "upstream", "build/p2/src", "build/p3/src"):
            with self.assertRaises(ValueError):
                telemetry.patch(ROOT / name)
        with self.assertRaises(ValueError):
            telemetry.patch(self.tree)


if __name__ == "__main__":
    unittest.main()
