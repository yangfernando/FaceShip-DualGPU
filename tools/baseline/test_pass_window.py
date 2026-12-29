"""Synthetic CPU fixtures for the diagnostic row join, tick checks and estimates."""

import csv
import json
from pathlib import Path
import tempfile
import unittest

import pass_window as pw
from test_window import TIMER, VULKAN


def raw_row(n, rate=2, bits=64, start=None):
    base = n * 10000000 if start is None else start
    fields = dict(row=n-1, game_frame=n+3799, shown=1, slot=(n-1) % 2, trace_frame=n,
                  width=3840, rows=2160, rate=rate, paths=1, bounces=4, bits=bits,
                  period_ns=1.0, phase=(0, 3, 1, 2)[n % 4] if rate > 1 else 0)
    fields["tick0"] = base
    for i, stage in enumerate(pw.PASSES, 1):
        us = 4000 if stage == "bounce" else 10
        fields[stage + "_us"] = us
        base = (base + us*1000) % (1 << bits)
        fields[f"tick{i}"] = base
    return fields


def frame(n, gpu=8000):
    return dict(game_frame=n+3799, shown=1, gpu_us=gpu, image_wait_us=0, gpu_end_us=n*10000 + 4500,
                cpu_us=300, blended=0, start_us=n*10000, end_us=n*10000+9000,
                wait_us=300, present_us=200, blend_us=0)


def write_rows(path, rows, header):
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=header)
        writer.writeheader()
        writer.writerows(rows)


class PassWindow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.trace = self.folder / "frames.trace.csv"

    def audit(self, records, frames=None, rate=2):
        write_rows(self.trace, records, pw.HEADER)
        return pw.read_audit(self.trace, frames or [frame(1), frame(2)], 3840, rate, 1, 4)[0]

    def test_tick_wrap_and_period(self):
        raw = raw_row(1, bits=32, start=(1 << 32)-5000)
        stages, end = pw.duration_us(raw, 1, 32)
        self.assertEqual(stages["corners"], 10)
        self.assertEqual(end, 4125)
        with self.assertRaises(ValueError):
            pw.duration_us(raw, 2, 32)

    def test_reject_bad_draw_or_stage(self):
        second = raw_row(2)
        for field, value in dict(row=0, game_frame=3800, shown=0, slot=0, rows=2503, width=3818, trace_frame=3,
                                 rate=1, paths=2, bounces=3, phase=0, tick1=0, tick5=-1,
                                 direct_us="NaN", layer_us=0, bounce_us=1000, period_ns=0, bits=31).items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.audit([raw_row(1), {**second, field: value}])

    def test_outside_parent_draw(self):
        for change in ({"gpu_us": 4000}, {"gpu_end_us": 14100}, {"gpu_end_us": 25000}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.audit([raw_row(1)], [{**frame(1), **change}])

    def test_clip_and_exclusion(self):
        records = [raw_row(n) for n in range(1, 6)]
        frames = [frame(n) for n in range(1, 6)]
        records[1]["shown"] = frames[1]["shown"] = 0
        frames[2]["gpu_us"] = ""
        frames[3]["gpu_us"] = 10000
        audit = self.audit(records, frames)
        p1 = {"bytes": 16588800, "mean_us": 1000, "p95_us": 1200}
        out = pw.summarize(audit, "3800-3803", 3, p1)
        self.assertEqual((out["paired"], out["missing_gpu"], out["shown_traces"]), (2, 1, 3))
        self.assertEqual(out["gpu_mean_ms"], 9.0)
        self.assertEqual(out["bounce_mean_ms"], 4.0)
        self.assertEqual(out["bounce_share"], 4/9)
        self.assertEqual(out["ideal_speedup"], 9/7)
        self.assertTrue(out["payload_matches_p1"])
        self.assertEqual(out["serial_transfer_estimate"]["mean_us"]["speedup"], 9/8)
        with self.assertRaises(ValueError):
            pw.summarize(audit, "3801-3802", 1, p1)

    def test_full_rate_and_variable_rows(self):
        records = [dict(raw_row(1, 1), rows=2502), raw_row(2, 1)]
        audit = self.audit(records, rate=1)
        result = pw.summarize(audit, "3800-3801", 2, None)
        self.assertEqual(result["half_payload_bytes"], [66355200, 3840*1251*16])

    def test_end_to_end_and_missing_trace(self):
        log = "\n".join([VULKAN, TIMER, "stopping after the requested time"])
        plan = dict(command=["game", "--frame-log", "frames.csv", "--window", "1920x1080", "--aspect", "16:9"],
                    settings=pw.run.settings(4, 3840), exe_sha256="a"*64,
                    env={"SB4_TRACE_TIMER": "1", "SB4_PT_RATE": "2", "SB4_PT_PATHS": "1"})
        report = dict(mode="timing", passed=True, exit_code=2,
                      window={"frame_log_rows": 240}, **pw.run.trace_report(log))
        (self.folder / "plan.json").write_text(json.dumps(plan))
        (self.folder / "report.json").write_text(json.dumps(report))
        (self.folder / "game.log").write_text(log)
        write_rows(self.folder / "frames.csv", [frame(i) for i in range(1, 241)], list(frame(1)))
        records = [raw_row(i) for i in range(1, 241)]
        write_rows(self.trace, records, pw.HEADER)
        out = pw.analyze(self.folder, ["3800-3804"], None)
        self.assertEqual(out["trace_rows_checked"], 240)
        self.assertEqual(out["windows"][0]["paired"], 5)
        write_rows(self.trace, records[:-1], pw.HEADER)
        with self.assertRaises(ValueError):
            pw.analyze(self.folder, ["3800-3804"], None)


if __name__ == "__main__":
    unittest.main()
