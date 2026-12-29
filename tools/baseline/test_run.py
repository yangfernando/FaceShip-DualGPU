"""Synthetic, CPU-only checks. No external files or game processes."""
import json
import contextlib
import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import run


VULKAN = "[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution 1280x720, 1x MSAA, presenting Some(IMMEDIATE)\n"
TIMER = "[trace] card's time (ms, medians): " + " ".join(
    f"{key} 3.25" for key in run.PASSES) + "\n"


class Baseline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def disc(self):
        sys = self.root / "sys"
        sys.mkdir()
        boot = bytearray(32)
        boot[:6] = b"SB4E01"
        boot[24:28] = bytes.fromhex("5D1C9EA3")
        (sys / "boot.bin").write_bytes(boot)
        (sys / "bi2.bin").write_bytes(b"fixture")
        (sys / "fst.bin").write_bytes(b"fixture")
        (self.root / "files/StageData/fixture").mkdir(parents=True)
        header = [0] * 64
        header[0], header[18], header[36], header[56] = 256, 0x80000000, 4, 0x80000000
        (sys / "main.dol").write_bytes(struct.pack(">64I", *header) + bytes(4))

    def test_header_and_dol_bounds(self):
        self.disc()
        self.assertEqual(run.check_disc(self.root)["game_id"], "SB4E01")
        file = self.root / "sys/main.dol"
        file.write_bytes(file.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "main.dol"):
            run.check_disc(self.root)

    def test_region(self):
        self.disc()
        boot = self.root / "sys/boot.bin"
        boot.write_bytes(b"SB4K01" + boot.read_bytes()[6:])
        with self.assertRaisesRegex(ValueError, "boot.bin"):
            run.check_disc(self.root)

    def test_requested_timeout(self):
        stop = "stopping after the requested time\n"
        run.verify_stop(2, stop)
        for code, text in [(0, ""), (2, ""), (3, stop), (1, stop)]:
            with self.assertRaises(ValueError):
                run.verify_stop(code, text)

    def test_switch_and_run_id_reuse(self):
        (self.root / "exefs").mkdir()
        (self.root / "exefs/main").write_bytes(b"NSO0")
        a = run.parse_args(["unique", "--disc", str(self.root)])
        with patch.object(run, "RUNS", self.root / "runs"), patch("run.subprocess.run") as launch:
            with self.assertRaisesRegex(ValueError, "NSO0"):
                run.run(a)
            report = json.loads((run.RUNS / "unique/report.json").read_text(encoding="utf-8"))
            self.assertFalse(report["passed"])
            with self.assertRaises(FileExistsError):
                run.run(a)
            launch.assert_not_called()

    def test_separate_modes_and_input(self):
        common = ["trial", "--game", "sb4-game.exe", "--disc", "input",
                  "--stick=-0.5,0@f55", "--press", "A@f3", "--mode"]
        cmd, env = run.launch_args(run.parse_args(common + ["timing"]), self.root)
        self.assertIn("--frame-log", cmd)
        self.assertIn("-0.5,0@f55", cmd)
        self.assertIn("SB4_TRACE_TIMER", env)
        self.assertNotIn("SB4_PT_LOG", env)
        self.assertNotIn("--dump-frames", cmd)
        cmd, env = run.launch_args(run.parse_args(common + ["capture"]), self.root)
        self.assertNotIn("--frame-log", cmd)
        self.assertNotIn("SB4_TRACE_TIMER", env)
        self.assertIn("SB4_PT_LOG", env)
        self.assertIn("--dump-frames", cmd)

    def test_control_and_new_file(self):
        options = ["trial", "--game", "sb4-game.exe", "--disc", "input",
                   "--stage-anywhere", "--control", "--mode"]
        a = run.parse_args(options + ["capture", "--new-file", "--press", "A@f3000"])
        cmd, env = run.launch_args(a, self.root)
        self.assertIn("A@f530", cmd)
        self.assertIn("B@f530", cmd)
        self.assertIn("-0.55,-0.33@f1380", cmd)
        self.assertEqual(cmd.count("--press"), 13)
        self.assertLess(cmd.index("A@f2600"), cmd.index("A@f3000"))
        self.assertEqual(env["SB4_STAGE_ANYWHERE"], "1")
        self.assertEqual(env["SB4_CTL"], str(self.root / "control.txt"))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            run.parse_args(options + ["timing"])

    def test_warp_does_not_imply_scene_reached(self):
        a = run.parse_args(["trial", "--game", "sb4-game.exe", "--disc", "input",
                            "--mode", "capture", "--stage-anywhere", "--stage", "Fixture:2"])
        cmd, env = run.launch_args(a, self.root)
        self.assertEqual(cmd[cmd.index("--stage") + 1], "Fixture:2")
        self.assertNotIn("SB4_CTL", env)
        self.assertEqual(run.warp_report("", a.stage)["issued"], [])
        log = "[warp] asked for Fixture at frame 3400\n[warp] scenario 2 chosen 300 frames after\n"
        report = run.warp_report(log, a.stage)
        self.assertEqual(report["issued"], [{"stage": "Fixture", "frame": 3400}])
        self.assertEqual(report["selected"], [{"scenario": 2, "after": 300}])
        self.assertFalse(report["scene_confirmed"])

    def test_gpu_and_resolution(self):
        run.verify_renderer(run.trace_report(VULKAN + TIMER), 1280)
        for line in (VULKAN.replace("5090", "4090"), VULKAN.replace("1280", "1200"), ""):
            with self.assertRaises(ValueError):
                run.verify_renderer(run.trace_report(line + TIMER), 1280)

    def test_internal_dimensions_and_output_window(self):
        for mode in ("capture", "timing"):
            for width, window, resolution in [(1280, "1280x720", "scale"),
                                              (1920, "1920x1080", "scale"),
                                              (3840, "1920x1080", "2160p")]:
                with self.subTest(mode=mode, width=width):
                    a = run.parse_args(["size", "--disc", "input", "--game", "sb4-game.exe",
                                        "--mode", mode, "--width", str(width)])
                    cmd, _ = run.launch_args(a, self.root)
                    self.assertEqual(cmd[cmd.index("--window") + 1], window)
                    self.assertNotIn("--scale", cmd)
                    if width == 3840:
                        self.assertEqual(cmd[cmd.index("--aspect") + 1], "16:9")
                    else:
                        self.assertNotIn("--aspect", cmd)
                    self.assertIn(f'internal_resolution = "{resolution}"',
                                  run.settings(a.bounces, a.width).splitlines())

    def test_4k_log_rejects_clamped_and_resized_frames(self):
        expected = VULKAN.replace("1280x720", "3840x2160")
        run.verify_renderer(run.trace_report(expected + TIMER), 3840)
        for size in ("3818x2020", "1920x1080", "3840x2159"):
            clamped = VULKAN.replace("1280x720", size)
            for history in (clamped, expected + clamped):
                with self.subTest(size=size), self.assertRaises(ValueError):
                    run.verify_renderer(run.trace_report(history + TIMER), 3840)

    def test_4k_plan_writes_fixed_lines(self):
        self.disc()
        game = self.root / "sb4-game.exe"
        game.write_bytes(b"synthetic fixture")
        a = run.parse_args(["four-k", "--disc", str(self.root), "--game", str(game),
                            "--mode", "timing", "--width", "3840"])
        with patch.object(run, "RUNS", self.root / "runs"), patch("run.subprocess.run") as launch:
            launch.side_effect = OSError("stop before launch")
            with self.assertRaisesRegex(OSError, "stop before launch"):
                run.run(a)
            directory = run.RUNS / "four-k"
            plan = json.loads((directory / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["settings"], (directory / "settings.toml").read_text(encoding="utf-8"))
            self.assertIn('internal_resolution = "2160p"', plan["settings"].splitlines())
            self.assertEqual(plan["command"], launch.call_args.args[0])

    def test_pt_evidence_and_units(self):
        r = run.trace_report(VULKAN + TIMER * 2)
        self.assertEqual(r["completed_timer_samples_min"], 480)
        self.assertEqual(r["timer_blocks_ms"][0]["bounce"], 3.25)
        self.assertFalse(run.trace_report("[trace] frame 42: not traced from here on")["pt_observed"])
        self.assertTrue(run.trace_report("[trace] frame 43: traced from here on")["pt_observed"])
        self.assertFalse(run.trace_report("[render] path tracing: pipelines compiled in 3 s")["pt_observed"])
        with self.assertRaises(ValueError):
            run.verify_renderer(run.trace_report(VULKAN + TIMER + "[render] path tracing is off: error"), 1280)
        with self.assertRaises(ValueError):
            run.trace_report(TIMER.replace("direct", "missing"))

    def test_frame_csv_units_hidden_and_missing(self):
        path = self.root / "frames.csv"
        path.write_text("start_us,end_us,cpu_us,wait_us,present_us,gpu_us,game_frame,blended,shown\n"
                        "0,1000,1,1,1,1,1,0,1\n"
                        "1000,2000,1,1,1,1,2,0,0\n"
                        "2000,3000,500,200,300,1250,3,1,1\n"
                        "3000,4000,300,100,100,,4,0,1\n", encoding="utf-8")
        stats = run.summarize_rows(path, 1)
        self.assertEqual(stats["shown_after_skip"], 2)
        self.assertEqual(stats["gpu_ms"]["n"], 1)
        self.assertEqual(stats["gpu_ms"]["p95"], 1.25)
        self.assertEqual(stats["cpu_ms"]["mean"], 0.4)
        self.assertEqual(stats["shown_per_second"], 1000)
        with self.assertRaises(ValueError):
            run.summarize_rows(path, 3)


if __name__ == "__main__":
    unittest.main()
