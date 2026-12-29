"""Synthetic, CPU-only checks of the supplemental P1 timing harness."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from test_transport import ROOT, devices, fixture

sys.path.insert(0, str(ROOT / "tools/validation"))
import overlap as ov


def options(**fields):
    return {"rates": [1, 2], "overlap": [1024], "frames": 5, "warmup": 2, "timeout": 30, **fields}


def paired(case):
    obj = fixture(case)
    obj.update(compute_threads=1048576, queue_family=0, compute_queue=1, transfer_queue=0)
    if case.get("async_compute"):
        obj.update(compute_family=2, compute_queue=0)
    for frame in obj["results"]:
        frame.update(compute_us=30, concurrent_transfer_us=25, combined_us=40, concurrent_first=bool(frame["serial"] % 2))
    return obj


class OverlapTests(unittest.TestCase):
    def setUp(self):
        self.jobs = ov.matrix(options())
        self.cards = ov.vt.inventory(devices(), host_import=True)
        self.case = self.jobs["r1-n1024-timing"]

    def test_matrix(self):
        jobs = ov.matrix(options(overlap=[1, 32768]))
        self.assertEqual(len(jobs), 8)
        for case in jobs.values():
            self.assertEqual((case["width"], case["height"], case["mode"], case["segments"]),
                             (3840, 2160, "import", 4))
            self.assertEqual(ov.cli(case).count("--overlap"), 1)
            self.assertNotIn("--async-compute", ov.cli(case))
            row = ov.validate(paired(case), case, self.cards)
            self.assertEqual("saved_us" in row, not case["verify"])
        for levels in ([0], [1, 1], [32769]):
            with self.assertRaises(ValueError):
                ov.matrix(options(overlap=levels))

    def test_paired_statistics(self):
        raw = paired(self.case)
        result = ov.validate(raw, self.case, self.cards)
        self.assertEqual(result["transfer_us"]["mean"], 27)
        self.assertEqual(result["serial_sum_us"]["mean"], 57)
        self.assertEqual(result["added_to_compute_us"]["mean"], 10)
        self.assertEqual(result["serial_over_combined"], 57/40)
        self.assertEqual(result["saved_us"]["mean"], 17)
        raw["results"][0]["combined_us"] = 200
        result = ov.validate(raw, self.case, self.cards)
        self.assertLess(result["saved_us"]["mean"], 0)
        self.assertEqual(result["combined_us"]["p95"], 200)

    def test_metadata_and_durations(self):
        for field, value in dict(compute_threads=1, compute_queue=0, transfer_queue=1,
                                 queue_family=-1, overlap=1025, verify=True).items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                ov.validate({**paired(self.case), field: value}, self.case, self.cards)
        for field, value in dict(compute_us=0, combined_us=float("nan"), concurrent_transfer_us=41,
                                 concurrent_first=True).items():
            raw = paired(self.case)
            raw["results"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                ov.validate(raw, self.case, self.cards)

    def test_separate_queue_family(self):
        case = ov.matrix(options(async_compute=True))["r1-n1024-timing"]
        row = ov.validate(paired(case), case, self.cards)
        self.assertEqual((row["queue_family"], row["compute_family"]), (0, 2))
        self.assertEqual(ov.cli(case), ov.cli(self.case) + ["--async-compute"])
        for field, value in [("compute_family", 0), ("compute_family", -1), ("compute_family", None),
                             ("async_compute", False), ("compute_queue", 1), ("transfer_queue", 1)]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                ov.validate({**paired(case), field: value}, case, self.cards)
        with self.assertRaises(ValueError):
            ov.validate({**paired(self.case), "compute_family": 2}, self.case, self.cards)
        with self.assertRaises(ValueError):
            ov.matrix(options(async_compute=1))

    def _replay(self, async_compute, mismatch=False):
        jobs = ov.matrix(options(async_compute=async_compute))

        def fake(command, **kwargs):
            payload = devices() if command[1:] == ["--list"] else paired(next(
                item for item in jobs.values() if command[1:] == ov.cli(item)))
            if mismatch and payload.get("verify") is False:
                payload["compute_family"] = 3
            kwargs["stdout"].write(json.dumps(payload).encode())
            return subprocess.CompletedProcess(command, 0)

        with tempfile.TemporaryDirectory(dir=ROOT / "tests") as temp, \
                mock.patch.object(ov.vt, "RUNS", Path(temp)), \
                mock.patch.object(subprocess, "run", side_effect=fake) as runner, \
                mock.patch.object(ov, "ASYNC_EXE" if async_compute else "EXE", Path(__file__)), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            run = ["run", "cpu-only", "--overlap", "1024", "--frames", "5", "--warmup", "2"]
            if async_compute:
                run.append("--async-compute")
            self.assertEqual(ov.main(run), int(mismatch))
            self.assertEqual(ov.main(["check", "cpu-only"]), int(mismatch))
            summary = Path(temp) / "cpu-only/summary.md"
            self.assertEqual("不同队列族" in summary.read_text(encoding="utf-8"), async_compute)
            if mismatch:
                self.assertEqual(runner.call_count, 3)
                self.assertIn("compute_family", summary.read_text(encoding="utf-8"))
                return
            self.assertEqual(summary.read_text(encoding="utf-8").count("| 1024 |"), 2)
            summary.write_text("changed", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "summary"):
                ov.main(["check", "cpu-only"])
            self.assertEqual(runner.call_count, 5)

    def test_serial_and_replay(self):
        self._replay(False)

    def test_async_and_replay(self):
        self._replay(True)

    def test_async_verify_must_match_timing(self):
        self._replay(True, mismatch=True)


if __name__ == "__main__":
    unittest.main()
