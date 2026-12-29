"""P3 launcher CPU tests. All process calls are intercepted, including the probe."""

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent


def local(name):
    spec = importlib.util.spec_from_file_location("_p3_test_" + name, HERE / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Avoid collisions with P0 run.py and P2 build.py in a larger test suite.
old_path = sys.path.copy()
old_build = sys.modules.get("build")
try:
    sys.modules["build"] = local("build")
    p3 = local("run")
finally:
    sys.path[:] = old_path
    if old_build is None:
        sys.modules.pop("build", None)
    else:
        sys.modules["build"] = old_build


READY = "[p3-ready] primary=01:00.0 worker=03:00.0 reverse=false\n"
BRIDGE = "[p3-bridge] trace_frame=1 game_frame=1 slot=0\n"
DOL = "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281"
DEVICES = [{"pci": f"0{bus}:00.0", "uuid": str(bus)*32, "aliases": [bus], "luid": str(bus)*16,
            "host_import": True, "host_alignment": 4096} for bus in (1, 3)]


def arg(command, flag):
    return command[command.index(flag)+1]


def probe_output(command):
    if command[1:] == ["--list"]:
        return {"devices": DEVICES}
    out = {k: arg(command, "--"+k) for k in ("src", "dst", "mode")}
    for k in ("width", "height", "rate", "frames", "warmup", "segments", "delay_ms"):
        out[k] = int(arg(command, "--"+k.replace("_", "-")))
    for end in ("src", "dst"):
        out[end+"_uuid"] = next(d["uuid"] for d in DEVICES if d["pci"] == out[end])
        out[end+"_images"] = ["DEVICE_LOCAL"] * 2
    width = out["width"] // out["rate"]
    rows = out["height"] // out["rate"] // 2
    size = width * rows * 16
    mem = "HOST_VISIBLE | HOST_COHERENT"
    # All accepted launcher resolutions have a half-height divisible by four
    # except 1080p rate 2. Derive segment boundaries separately for odd spans.
    ranges = []
    for i in range(4):
        begin, end = rows*i//4, rows*(i+1)//4
        length = width * (end-begin) * 16
        ranges.append(dict(start_row=rows+begin, rows=end-begin, bytes=length,
                           offsets=[0, length//2], src_memory=mem, dst_memory=mem))
    out.update(verify="--verify" in command, slots=3, rows=rows, start_row=rows, bytes=size,
               trace_width=width, trace_height=2*rows, ranges=ranges, results=[])
    for frame in range(out["frames"]):
        serial = frame + out["warmup"]
        out["results"].append(dict(frame=frame, serial=serial, slot=serial % 3, verified=True,
                                   previous_serial=serial-3 if serial >= 3 else None,
                                   out_us=10, in_us=12, cpu_us=0, total_us=20))
    return out


class Launcher(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        build = root / "build"
        build.mkdir()
        (root / "runs").mkdir()
        self.folder = root / "runs/cpu"
        self.exe = build / "sb4-game.exe"
        self.probe = build / "vk-transfer.exe"
        self.exe.write_bytes(b"synthetic game placeholder")
        self.probe.write_bytes(b"synthetic probe placeholder")
        (build / "manifest.json").write_text(json.dumps({"exe": p3.digest(self.exe)}))
        stack.enter_context(mock.patch.multiple(p3, ROOT=root, BUILD=build, EXE=self.exe, probe=self.probe))
        stack.enter_context(mock.patch.object(p3.baseline, "check_disc", return_value={"dol_sha256": DOL}))
        stack.enter_context(mock.patch.object(p3.shutil, "disk_usage", return_value=mock.Mock(free=10**12)))
        stack.enter_context(mock.patch.dict(os.environ, {"SB4_P3_INJECT_STALE": "1", "SB4_P2_MIRROR": "1"}))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.calls = []
        self.probes = []
        self.responses = []
        self.bad_probe = False
        stack.enter_context(mock.patch.object(subprocess, "run", side_effect=self.respond))

    def respond(self, command, **kwargs):
        f = kwargs["stdout"]
        if Path(command[0]) == self.probe:
            self.probes.append(command)
            data = probe_output(command)
            if self.bad_probe and "--verify" in command:
                data["results"][-1]["verified"] = False
            f.write(json.dumps(data).encode())
            return subprocess.CompletedProcess(command, 0)
        self.assertEqual(Path(command[0]), self.exe)
        self.calls.append((command, kwargs["env"]))
        code, log = self.responses.pop(0)
        f.write(log.encode())
        if "--frame-log" in command:
            Path(arg(command, "--frame-log")).write_text(
                "shown,game_frame,blended,cpu_us,gpu_us,present_us,wait_us,start_us,end_us\n"
                "1,3800,0,500,700,25,4,0,1000\n", encoding="utf-8")
        return subprocess.CompletedProcess(command, code)

    def launch(self, flags, *responses):
        self.responses = list(responses)
        p3.launch(p3.parse(["cpu", *flags.split()]))
        self.assertFalse(self.responses)
        return self.json("report.json")

    def json(self, name):
        return json.loads((self.folder / name).read_text(encoding="utf-8"))

    def assert_single(self, flags):
        self.assertFalse(any(k.startswith("SB4_P3") or k == "SB4_P2_MIRROR" for k in flags))

    def test_single_play_and_isolated_nand(self):
        result = self.launch("--single --width 3840", (0, ""))
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.probes)
        self.assertFalse(result["dual"])
        self.assertTrue(result["passed"])
        cmd, env = self.calls[0]
        self.assert_single(env)
        self.assertEqual(env["SB4_P2_SPLIT"], "0")
        self.assertEqual(arg(cmd, "--window"), "1920x1080")
        self.assertEqual(Path(arg(cmd, "--nand")), self.folder.parent/"p3-play-data/nand")
        self.assertIn('internal_resolution = "2160p"', self.json("plan.json")["settings"])
        self.assertNotIn("--timeout", cmd)
        self.assertNotIn("--press", cmd)
        with self.assertRaises(FileExistsError):
            self.launch("--single")

    def test_injected_preflight_fallback(self):
        result = self.launch("--mgpu --reverse --flip --fail-probe", (0, ""))
        self.assertTrue(result["passed"])
        self.assertFalse(result["dual"])
        self.assertIn("injected", result["fallback"])
        self.assertFalse(self.probes)
        self.assertEqual(len(self.calls), 1)
        self.assert_single(self.calls[0][1])
        self.assertFalse(self.json("plan.json")["dual"])

    def test_strict_preflight_stops_before_game(self):
        with self.assertRaisesRegex(ValueError, "strict preflight"):
            self.launch("--require-dual --fail-probe")
        self.assertFalse(self.calls or self.probes)
        self.assertFalse(self.json("report.json")["passed"])

    def test_invalid_transfer_result_falls_back(self):
        self.bad_probe = True
        report = self.launch("--mgpu", (0, ""))
        self.assertEqual(len(self.probes), 2)
        self.assertIn("verified", report["fallback"])
        self.assert_single(self.calls[0][1])

    def test_dual_init_failure_retries_once_without_pair(self):
        report = self.launch("--mgpu --reverse --flip", (1, "[p3-error] startup no worker\n"), (0, ""))
        self.assertTrue(report["passed"])
        self.assertFalse(report["dual"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0][1]["SB4_P3"], "1")
        self.assert_single(self.calls[1][1])
        self.assertTrue(self.json("init-plan.json")["dual"])
        self.assertIn("startup", (self.folder/"init-game.log").read_text())
        self.assertIn("exit 1", self.json("plan.json")["fallback"])

    def test_strict_init_failure_never_restarts(self):
        with self.assertRaises(ValueError):
            self.launch("--require-dual", (1, "[p3-error] startup no worker\n"))
        self.assert_no_retry()

    def assert_no_retry(self):
        self.assertEqual(len(self.calls), 1)
        self.assertFalse((self.folder/"init-game.log").exists())
        self.assertFalse(self.json("report.json")["passed"])
        self.assertIsNone(self.json("report.json")["fallback"])

    def test_after_handshake_failure_never_restarts(self):
        with self.assertRaises(ValueError):
            self.launch("--mgpu", (3, READY + "[p3-error] queue timeout\n"))
        self.assert_no_retry()

    def test_after_first_picture_failure_never_restarts(self):
        with self.assertRaises(ValueError):
            self.launch("--mgpu", (1, "first picture handed to renderer\n[crash]\n"))
        self.assert_no_retry()

    def test_ready_but_no_transfer_cannot_pass(self):
        with self.assertRaisesRegex(ValueError, "evidence"):
            self.launch("--mgpu", (0, READY))
        self.assert_no_retry()

    def test_injected_stale_frame_fails_strict_run(self):
        with self.assertRaises(ValueError):
            self.launch("--require-dual --route title --stale 3", (1, READY + "[p3-error] stale frame\n"))
        self.assert_no_retry()
        self.assertEqual(self.calls[0][1]["SB4_P3_INJECT_STALE"], "3")

    def test_reverse_probe_and_script(self):
        log = (READY.replace("01:00.0 worker=03:00.0 reverse=false", "03:00.0 worker=01:00.0 reverse=true")
               + BRIDGE + "[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution "
               "3840x2160, 1x MSAA, presenting Some(MAILBOX)\n"
               "[warp] asked for IslandFleetGalaxy at frame 2620\n[warp] scenario 1 chosen 108 frames after\n"
               "[trace] card's time (ms, medians): " + " ".join(f"{p} 1.50" for p in p3.baseline.PASSES)
               + "\nstopping after the requested time\n")
        report = self.launch("--require-dual --route sky --width 3840 --reverse --rate 2 --paths 4 "
                             "--split 62 --frames 3900 3800 3800", (2, log))
        self.assertTrue(report["passed"] and report["dual"])
        self.assertEqual(len(self.probes), 2)
        probe = self.probes[1]
        self.assertEqual((arg(probe, "--src"), arg(probe, "--dst")), ("01:00.0","03:00.0"))
        self.assertEqual((arg(probe, "--segments"), arg(probe, "--frames")), ("4","5"))
        self.assertIn("--verify", probe)
        cmd, env = self.calls[0]
        self.assertEqual(arg(cmd, "--stage"), "IslandFleetGalaxy:1@f2620")
        self.assertIn("A@f530", cmd)
        self.assertEqual(Path(arg(cmd, "--nand")), self.folder/"nand")
        self.assertEqual(env["SB4_P3_REVERSE"], "1")
        self.assertNotIn("SB4_P3_FLIP", env)
        self.assertNotIn("SB4_P3_INJECT_STALE", env)
        self.assertEqual(env["SB4_P2_FRAMES"], "3800,3900")
        self.assertEqual(env["SB4_P2_SPLIT"], "62")
        self.assertEqual(env["SB4_PT_PATHS"], "4")
        self.assertIn("frame_interpolation = false", self.json("plan.json")["settings"])

    def test_forward_probe_row_flip_only(self):
        report = self.launch("--mgpu --flip", (0, READY + BRIDGE))
        probe = self.probes[1]
        self.assertTrue(report["passed"] and report["dual"])
        self.assertEqual((arg(probe, "--src"), arg(probe, "--dst")), ("03:00.0", "01:00.0"))
        self.assertNotIn("SB4_P3_REVERSE", self.calls[0][1])
        self.assertEqual(self.calls[0][1]["SB4_P3_FLIP"], "1")

    def test_incompatible_flags(self):
        for flags in ("--single --reverse", "--single --mgpu", "--require-dual --split 0",
                      "--mgpu --stale 1 --route sky", "--mgpu --frames 12", "--single --images",
                      "--require-dual --route sky --images --width 1920", "--require-dual --split 100"):
            with self.subTest(flags=flags), self.assertRaises(SystemExit):
                p3.parse(flags.split())
        self.assertFalse(self.probes or self.calls)


if __name__ == "__main__":
    unittest.main()
