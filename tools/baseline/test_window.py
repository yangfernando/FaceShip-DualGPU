"""CPU-only fixtures for window.py. No game, graphics driver or real run is required."""

import json
from pathlib import Path
import tempfile
import unittest

import run
import window


VULKAN = "[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution 3840x2160, 1x MSAA, presenting Some(MAILBOX)"
TIMER = "[trace] card's time (ms, medians): " + " ".join(f"{p} 2.00" for p in run.PASSES)
LOG = "\n".join([VULKAN, TIMER, "[warp] asked for IslandFleetGalaxy at frame 2620",
                 "[warp] scenario 1 chosen 108 frames after", "[input] scripted press at frame 3720",
                 TIMER, TIMER, "stopping after the requested time"])
CSV = """start_us,end_us,cpu_us,wait_us,present_us,blend_us,gpu_us,game_frame,blended,shown
0,1000,95,2,3,4,50,3599,0,1
1000,2000,110,3,4,5,700,3600,1,1
2000,3000,120,4,5,6,,3600,1,1
3000,4000,990,5,6,7,800,3601,0,0
4000,5000,130,6,7,8,900,3603,0,1
"""


class Analysis(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.plan = dict(command=["game", "--frame-log", "frames.csv", "--window", "1920x1080", "--aspect", "16:9"],
                         settings=run.settings(4, 3840), env={"SB4_TRACE_TIMER": "1"})
        self.report = dict(mode="timing", passed=True, exit_code=2,
                           window={"frame_log_rows": 5}, **run.trace_report(LOG))
        (self.folder / "plan.json").write_text(json.dumps(self.plan))
        (self.folder / "report.json").write_text(json.dumps(self.report))
        (self.folder / "game.log").write_text(LOG)
        (self.folder / "frames.csv").write_text(CSV)

    def test_inclusive_shown_with_missing_sample(self):
        report = window.analyze(self.folder, ["3600-3603", "3600-3600"])
        row, same = report["windows"]
        self.assertEqual(row["rows"], 4)
        self.assertEqual(row["unique_game_frames"], 3)
        self.assertEqual(row["unique_shown_game_frames"], 2)
        self.assertEqual(row["missing_game_frames"], 1)
        self.assertEqual(row["unshown_game_frames"], 1)
        self.assertEqual(row["shown_per_second"], 750)
        self.assertEqual(row["gpu_sample_fraction"], 2/3)
        self.assertEqual(row["nominal_pixels_with_gpu_sample"], 2 * 3840 * 2160)
        self.assertAlmostEqual(row["cpu_ms"]["mean"], 0.12)
        self.assertEqual(row["gpu_ms"]["p95"], 0.9)
        self.assertEqual(same["blended_shown"], 2)
        self.assertEqual(same["gpu_ms"]["n"], 1)

    def test_trace_blocks_not_aligned(self):
        trace = window.analyze(self.folder, ["3600-3600"], True)["trace_whole_run"]
        self.assertFalse(trace["aligned_to_csv"])
        self.assertEqual(trace["complete_blocks"], 3)
        self.assertEqual(len(trace["events"]), 3)
        self.assertEqual(trace["by_log_order"]["before_last_input"]["samples"], 240)
        after = trace["by_log_order"]["after_last_input"]
        self.assertEqual(after["samples"], 480)
        self.assertEqual(after["block_medians_ms"][1]["line"], 7)
        no_input = window.trace_groups(TIMER, run.trace_report(TIMER)["timer_blocks_ms"], False)
        self.assertEqual(no_input["by_log_order"]["no_scripted_input"]["blocks"], 1)

    def test_reject_bad_intervals(self):
        for span in ("3601-3601", "3500-3400", "0-1", "a-b"):
            with self.subTest(span=span), self.assertRaises(ValueError):
                window.analyze(self.folder, [span])

    def test_reject_failed_or_non_timing_or_partial(self):
        for updates in (dict(passed=False), dict(passed=1), dict(mode="capture"), dict(exit_code=3),
                        dict(window={"frame_log_rows": 6}), dict(timer_blocks_ms=[])):
            (self.folder / "report.json").write_text(json.dumps({**self.report, **updates}))
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                window.analyze(self.folder, ["3600-3603"])

    def test_reject_smaller_than_4k_even_if_marked_pass(self):
        for mismatch in ("3818x2020", "1920x1080"):
            wrong = LOG.replace("3840x2160", mismatch)
            (self.folder / "game.log").write_text(wrong)
            (self.folder / "report.json").write_text(json.dumps({**self.report, **run.trace_report(wrong)}))
            with self.subTest(mismatch=mismatch), self.assertRaises(ValueError):
                window.analyze(self.folder, ["3600-3603"])

    def test_bad_frame_fields(self):
        for invalid in ("-10", "bad"):
            (self.folder / "frames.csv").write_text(CSV.replace(",700,", f",{invalid},"))
            with self.assertRaises(ValueError):
                window.analyze(self.folder, ["3600-3603"])


if __name__ == "__main__":
    unittest.main()
