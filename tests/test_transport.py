"""Synthetic P1 fixtures exercise acceptance logic only. No Vulkan process runs here."""

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/validation"))
import transport as vt


def devices():
    return {"devices": [{"pci": "01:00.0", "uuid": "a" * 32, "aliases": [0, 1], "luid": "1" * 16,
                         "host_import": True, "host_alignment": 4096},
                        {"pci": "03:00.0", "uuid": "b" * 32, "aliases": [3, 4], "luid": "3" * 16,
                         "host_import": True, "host_alignment": 4096}]}


def options(**updates):
    return {**{k: list(v) for k, v in vt.DEFAULTS.items()},
            "frames": 1000, "warmup": 10, "delay_ms": 0, "timeout": 300, **updates}


def fixture(case):
    inventory = vt.inventory(devices())
    # Independent reference, including odd height, rate and half-height rounding.
    width, height, start, rows = {
        (1280, 1): (1280, 720, 360, 360),
        (1280, 2): (640, 360, 180, 180),
        (1920, 1): (1920, 1080, 540, 540),
        (1920, 2): (960, 540, 270, 270),
        (1281, 1): (1281, 721, 360, 361),
        (1281, 2): (641, 361, 180, 181),
        (3840, 1): (3840, 2160, 1080, 1080),
        (3840, 2): (1920, 1080, 540, 540),
    }[(case["width"], case["rate"])]
    ranges = []
    memory = "HOST_VISIBLE | HOST_COHERENT | HOST_CACHED"
    previous = start
    for n in range(1, case["segments"] + 1):
        next_row = start + (n * rows) // case["segments"]
        span = next_row - previous
        ranges.append(dict(start_row=previous, rows=span, bytes=width * span * 16, offsets=[0, width * span * 8],
                           src_memory=memory, dst_memory=memory))
        previous = next_row
    return {**case, "src_uuid": inventory[case["src"]], "dst_uuid": inventory[case["dst"]],
            "trace_width": width, "trace_height": height, "start_row": start,
            "rows": rows, "bytes": width * rows * 16, "slots": 3,
            "src_images": ["DEVICE_LOCAL"] * 2, "dst_images": ["DEVICE_LOCAL"] * 2, "ranges": ranges,
            "results": [dict(frame=i, slot=(i + case["warmup"]) % 3, verified=case["verify"],
                             serial=i + case["warmup"], previous_serial=i + case["warmup"] - 3
                             if i + case["warmup"] >= 3 else None,
                             out_us=10, cpu_us=0 if case["mode"] == "import" else 1,
                             in_us=10, total_us=25 + i) for i in range(case["frames"])]}


class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.case = vt.matrix(options(frames=5))["odd-r2-reverse-copy-s1-verify"]
        self.inventory = vt.inventory(devices())

    def test_matrix_geometry_and_modes(self):
        self.assertEqual(len(vt.matrix(options())), 32)
        jobs = vt.matrix(options(frames=4, segments=[1, 2, 4], modes=["copy", "import"]))
        self.assertEqual(len(jobs), 192)
        for case in jobs.values():
            result = vt.validate(fixture(case), case, self.inventory)
            if case["width"] == 3840:
                self.assertEqual(result["bytes"], {1: 66355200, 2: 16588800}[case["rate"]])
            self.assertEqual("--verify" in vt.cli(case), case["verify"])

    def test_bad_options(self):
        for change in (dict(rates=[1, 1]), dict(rates=[True]), dict(frames=0), dict(warmup=-1),
                       dict(timeout=0), dict(segments=[3]), dict(delay_ms=-1), dict(passes=[])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                vt.matrix(options(**change))

    def test_duplicate_or_missing_gpu(self):
        for changes in (dict(aliases=[0]), dict(aliases=[]), dict(pci="01:00.0"),
                        dict(pci="04:00.0"), dict(uuid="A" * 32), dict(uuid="0" * 32), dict(luid="1" * 16),
                        dict(host_import=False), dict(host_alignment=4095)):
            data = devices()
            data["devices"][1].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                vt.inventory(data, host_import=True)

    def test_quantiles_and_units(self):
        case = {**self.case, "frames": 1000}
        data = fixture(case)
        data["results"][0]["total_us"] = 1025
        out = vt.validate(data, case, self.inventory)
        self.assertEqual((out["total_p50_us"], out["total_p95_us"], out["total_p99_us"]), (525, 975, 1015))
        self.assertEqual(out["mean_us"], 525.5)
        self.assertEqual(out["effective_GBps"], 641 * 181 * 16 / 525.5 / 1000)

    def test_reject_bad_config(self):
        for key, value in dict(src="03:00.0", dst_uuid="a" * 32, mode="import", rate=1,
                               slots=2, trace_width=640, trace_height=360, start_row=181,
                               rows=180, bytes=641 * 181 * 8, frames=4, verify=1, segments=4,
                               results=fixture(self.case)["results"][:-1]).items():
            data = fixture(self.case)
            data[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                vt.validate(data, self.case, self.inventory)

    def test_reject_bad_frame(self):
        for key, value in dict(slot=0, frame=2, verified=False, serial=10, previous_serial=None,
                               out_us=-1, cpu_us=float("inf"), total_us=20, in_us=float("nan")).items():
            data = fixture(self.case)
            data["results"][3][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                vt.validate(data, self.case, self.inventory)

    def test_ring_first_use_and_wrap(self):
        case = {**self.case, "warmup": 0}
        data = fixture(case)
        vt.validate(data, case, self.inventory)
        self.assertEqual([r["previous_serial"] for r in data["results"]], [None, None, None, 0, 1])
        del data["results"][0]["previous_serial"]
        with self.assertRaises(ValueError):
            vt.validate(data, case, self.inventory)

    def test_reject_bad_image_memory_and_segment_count(self):
        for key, value in [("src_images", ["DEVICE_LOCAL"]), ("src_images", ["HOST_VISIBLE"] * 2),
                           ("dst_images", ["DEVICE_LOCAL", "NOT_DEVICE_LOCAL"]), ("ranges", [])]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                vt.validate({**fixture(self.case), key: value}, self.case, self.inventory)

    def test_odd_split_offsets_and_host_properties(self):
        case = {**self.case, "segments": 4, "mode": "import"}
        valid = fixture(case)
        self.assertEqual([r["rows"] for r in valid["ranges"]], [45, 45, 45, 46])
        # A partial overlap between source and destination stages is valid with segments.
        valid["results"][0]["total_us"] = 15
        vt.validate(valid, case, self.inventory)
        for key, value in [("offsets", [0, 1]), ("offsets", [False, 46 * 641 * 8]),
                           ("start_row", 314), ("rows", 45), ("bytes", 46 * 641 * 8),
                           ("src_memory", "HOST_VISIBLE"), ("dst_memory", "HOST_COHERENT")]:
            data = fixture(case)
            data["ranges"][-1][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                vt.validate(data, case, self.inventory)

    def test_cpu_copy_duration_matches_mode(self):
        for mode, cpu in [("copy", 0), ("import", 1)]:
            case = {**self.case, "mode": mode}
            data = fixture(case)
            data["results"][-1]["cpu_us"] = cpu
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                vt.validate(data, case, self.inventory)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir=ROOT / "tests")))
        stack.enter_context(mock.patch.object(vt, "RUNS", self.folder))
        self.runner = stack.enter_context(mock.patch.object(subprocess, "run"))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.args = ["run", "cpu-only", "--exe", __file__, "--sizes", "odd", "--rates", "2",
                     "--directions", "reverse", "--frames", "5"]
        self.jobs = vt.matrix(options(sizes=["odd"], rates=[2], directions=["reverse"], frames=5))

    def fake_run(self, command, **kwargs):
        if command[1:] == ["--list"]:
            obj = devices()
        else:
            case = next(candidate for candidate in self.jobs.values() if vt.cli(candidate) == command[1:])
            obj = fixture(case)
        kwargs["stdout"].write(json.dumps(obj).encode("utf-8"))
        return subprocess.CompletedProcess(command, 0)

    def test_serial_and_offline(self):
        self.runner.side_effect = self.fake_run
        self.assertEqual(vt.main(self.args), 0)
        target = self.folder / "cpu-only"
        report = vt.load_json(target / "report.json")
        self.assertTrue(report["complete"])
        self.assertFalse(report["full_matrix_for_selected_modes_and_segments"])
        self.assertEqual(len(report["results"]), 2)
        self.assertNotIn("-verify", (target / "summary.md").read_text(encoding="utf-8"))
        self.assertEqual(vt.main(["check", "cpu-only"]), 0)
        with self.assertRaises(FileExistsError):
            vt.main(self.args)
        (target / f"{next(iter(self.jobs))}.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            vt.main(["check", "cpu-only"])
        self.assertEqual(self.runner.call_count, 3)

    def test_process_timeout_and_failed_exit(self):
        self.runner.side_effect = subprocess.TimeoutExpired("synthetic", 5)
        self.assertEqual(vt.main(self.args), 1)
        self.assertTrue(vt.load_json(self.folder / "cpu-only/devices.status.json")["timeout"])
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess([], 3)
        self.args[1] = "cpu-only-2"
        self.assertEqual(vt.main(self.args), 1)
        self.assertIn("exit_code", vt.load_json(self.folder / "cpu-only-2/report.json")["errors"]["devices"])

    def test_invalid_run_id(self):
        with self.assertRaises(ValueError):
            vt.main(["check", "../other"])
        self.runner.assert_not_called()

    def test_offline_layout_check_even_if_digest_replaced(self):
        self.runner.side_effect = self.fake_run
        self.assertEqual(vt.main(self.args), 0)
        target = self.folder / "cpu-only"
        case = next(iter(self.jobs))
        source = target / f"{case}.json"
        status = target / f"{case}.status.json"
        raw = vt.load_json(source)
        raw["ranges"][0]["offsets"][1] -= 8
        vt.write_json(source, raw)
        vt.write_json(status, {**vt.load_json(status), "stdout_sha256": vt.digest(source)})
        with self.assertRaisesRegex(ValueError, "offsets"):
            vt.main(["check", "cpu-only"])
        self.assertEqual(self.runner.call_count, 3)

    def test_duplicate_fields_and_typed_report(self):
        self.runner.side_effect = self.fake_run
        self.assertEqual(vt.main(self.args), 0)
        path = self.folder / "cpu-only/report.json"
        contents = vt.load_json(path)
        vt.write_json(path, {**contents, "complete": 1})
        with self.assertRaises(ValueError):
            vt.main(["check", "cpu-only"])
        path.write_text('{"complete":false,"complete":true}', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            vt.main(["check", "cpu-only"])

    def test_check_exported_tables(self):
        self.runner.side_effect = self.fake_run
        self.assertEqual(vt.main(self.args), 0)
        for name in ("summary.csv", "summary.md"):
            path = self.folder / "cpu-only" / name
            contents = path.read_bytes()
            path.write_bytes(contents + b"stale")
            with self.assertRaisesRegex(ValueError, name):
                vt.main(["check", "cpu-only"])
            path.write_bytes(contents)
        self.assertEqual(self.runner.call_count, 3)


if __name__ == "__main__":
    unittest.main()
