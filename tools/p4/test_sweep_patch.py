"""CPU-only tests for the optional cut sweep. Never modifies an existing build."""

import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SRC = Path("crates/render/src")
SPEC = importlib.util.spec_from_file_location("_p4_sweep_patch", HERE / "sweep.py")
sweep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sweep)


class SweepPatch(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.tree = Path(private.name)
        self.src = self.tree / SRC
        self.src.mkdir(parents=True)
        for file in ("renderer.rs", "p2_split_timer.rs"):
            shutil.copyfile(ROOT / "build/p4/src" / SRC / file, self.src / file)

    def test_patch_order_and_reentry(self):
        sweep.patch(self.tree)
        timer = (self.src / "p2_split_timer.rs").read_text(encoding="utf-8")
        self.assertLess(timer.index("crate::renderer::p4_cut()"), timer.index("static VALUE"))
        draw = (self.src / "renderer.rs").read_text(encoding="utf-8")
        self.assertLess(draw.index("return self.p4_sweep("), draw.index("return self.p4_repeat("))
        helper = draw.split("    fn p4_sweep(", 1)[1]
        self.assertNotIn("p2_child.take()", helper)
        self.assertNotIn("p3_bridge.take()", helper)
        self.assertIn("self.p4_stage(frame, blended, config, 2)", helper)
        with self.assertRaises(ValueError):
            sweep.patch(self.tree)

    def test_prior_builds_protected(self):
        for name in ("upstream", "stock", "build/p2/src", "build/p3/src", "build/p4/src"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                sweep.patch(ROOT / name)

    def test_missing_telemetry_anchor_fails_before_writing(self):
        timer = self.src / "p2_split_timer.rs"
        timer.write_text("fn p2_percentage() { }")
        renderer = self.src / "renderer.rs"
        before = renderer.read_bytes()
        with self.assertRaises(ValueError):
            sweep.patch(self.tree)
        self.assertEqual(renderer.read_bytes(), before)

    def test_rust_driver_with_mock_renderer(self):
        # Compile the actual sweep code against plain integer counters. No ash,
        # window, driver or game data is loaded by the fixture.
        rust = (HERE / "sweep.rs").read_text(encoding="utf-8")
        fixture = self.tree / "cpu.rs"
        fixture.write_text(MOCK + rust, encoding="utf-8")
        exe = self.tree / "cpu-test.exe"
        subprocess.run(["rustc", "--edition=2024", "--test", fixture, "-o", exe],
                       check=True, cwd=self.tree, timeout=60)
        subprocess.run([exe], check=True, cwd=self.tree, timeout=10,
                       env={**os.environ, "SB4_P4_SPLITS": "50,56,59,62,65"})


MOCK = r"""
type Result<T> = std::result::Result<T, String>;
struct Frame;
trait Blend {}
#[derive(Clone, Copy)]
struct P4Config { frame: u64, warmup: u32, draws: u32 }
#[derive(Default)]
struct Gpu { p3_bridge: Option<u32> }
#[derive(Default)]
struct Renderer {
    p2_child: Option<Box<Renderer>>, gpu: Gpu,
    p2_draws: u64, p2_traces: u64, p2_resources: u64, order: Vec<u32>, fail: bool,
}
fn p4_mode() -> Option<u32> { None }
impl Renderer {
    fn p4_stage(&mut self, _: &Frame, _: Option<&dyn Blend>, c: P4Config, mode: u32) -> Result<()> {
        assert_eq!(mode, 2);
        self.order.push(p4_cut().unwrap());
        if self.fail { return Err("interrupted".to_owned()); }
        let count = u64::from(c.warmup + 3*c.draws);
        self.p2_draws += count;
        self.p2_traces += count;
        let worker = self.p2_child.as_mut().unwrap();
        worker.p2_draws += count;
        worker.p2_traces += count;
        Ok(())
    }
}
#[test]
fn all_cuts_share_the_pair_and_errors_restore_the_override() {
    let c = P4Config { frame: 4000, warmup: 3, draws: 5 };
    let device = || Renderer { gpu: Gpu { p3_bridge: Some(33) }, p2_traces: 100, p2_draws: 120, ..Default::default() };
    let mut primary = device();
    primary.p2_child = Some(Box::new(device()));
    primary.p4_sweep(&Frame, None, c, p4_splits().unwrap().unwrap()).unwrap();
    assert_eq!(primary.order, vec![50,56,59,62,65]);
    assert_eq!(primary.p2_traces, 190);
    assert_eq!(primary.p2_child.as_ref().unwrap().p2_draws, 210);
    assert_eq!(p4_cut(), None);
    primary.fail = true;
    assert!(primary.p4_sweep(&Frame, None, c, &[40,60]).is_err());
    assert_eq!(p4_cut(), None);
    assert_eq!(primary.order.last(), Some(&40));
    assert_eq!(primary.gpu.p3_bridge, Some(33));
}
"""

if __name__ == "__main__":
    unittest.main()
