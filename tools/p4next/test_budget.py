"""CPU-only budget and startup checks with simulated launch, disk and probe inputs."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location("_p4next_test_" + name, HERE/(name+".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


paths = sys.path.copy()
prior = sys.modules.get("build")
try:
    sys.modules["build"] = load("build")
    app = load("run")
    budget = load("budget")
finally:
    sys.path[:] = paths
    if prior is not None:
        sys.modules["build"] = prior
    else:
        sys.modules.pop("build", None)


class Budget(unittest.TestCase):
    def test_patch_in_memory(self):
        render = app.ROOT/"build/p41/src/crates/render"
        def transformed(path, function):
            return function((render/path).read_text(encoding="utf-8"))
        self.assertIn("SB4_P4_BOUNCES", transformed("src/renderer.rs", budget.options))
        trace = transformed("src/trace.rs", budget.tracer)
        self.assertIn("paths: options.paths.clamp(1, 8)", trace)
        self.assertIn("bounces: options.bounces.clamp(1, 8)", trace)
        shader = transformed("shaders/pathtrace.wgsl", budget.shader)
        self.assertIn("clamp(trace.paths, 1u, 8u)", shader)
        self.assertIn("bounce < clamp(trace.bounces, 1u, 8u)", shader)
        self.assertIn("diffuse / f32(paths)", shader)
        self.assertIn("glows_met / f32(paths)", shader)
        bridge = transformed("src/p3_bridge.rs", budget.bridge)
        for field in ("paths", "bounces"):
            self.assertIn(f"!(1..=8).contains(&self.{field})", bridge)
        for path in ("upstream", "stock", "build/p41/src"):
            with self.assertRaises(ValueError):
                budget.patch(app.ROOT / path)

    def test_budget_boundaries(self):
        a = app.parse([])
        self.assertEqual((a.dual, a.paths, a.bounces), (False, 1, 4))
        for n in range(1,9):
            a = app.parse(["--paths",str(n),"--bounces",str(9-n)])
            self.assertEqual((a.paths,a.bounces), (n,9-n))
        for bad in ("--paths 0","--paths 9","--bounces 0","--bounces 9","--single --adaptive",
                    "--single --local-worker","--single --mgpu","--require-dual --split 0"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                app.parse(bad.split())

    def test_bad_evidence(self):
        a = app.parse(["--paths","8","--bounces","7"])
        line = "[p45-budget] worker=0 pci=01:00.0 paths=8 bounces=7 rate=1 game_frame=1 trace_frame=1"
        self.assertEqual(app.check_budget(line,a,False)["paths"],8)
        for change in (line.replace("paths=8","paths=4"),line.replace("bounces=7","bounces=4"),""):
            with self.assertRaises(ValueError):
                app.check_budget(change,a,False)
        with self.assertRaises(ValueError):
            app.check_budget(line,a,True)

    def simulated(self, flags, retry=False):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        build = root/"build"
        build.mkdir()
        (root/"runs").mkdir()
        exe = build/"sb4-game.exe"
        exe.write_bytes(b"synthetic placeholder")
        (build/"manifest.json").write_text(json.dumps({"exe":app.digest(exe)}))
        stack.enter_context(mock.patch.multiple(app, ROOT=root, BUILD=build, EXE=exe))
        stack.enter_context(mock.patch.object(app.baseline,"check_disc",return_value={
            "dol_sha256":"abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281"}))
        stack.enter_context(mock.patch.object(app,"preflight",return_value={}))
        calls = []

        def process(cmd, **kwargs):
            env = kwargs["env"]
            calls.append((cmd, env))
            log = kwargs["stdout"]
            if retry and len(calls) == 1:
                log.write(b"[p3-error] startup failure\n")
                return subprocess.CompletedProcess(cmd,1)
            for role in range(2 if env.get("SB4_P3") else 1):
                pci = ("01:00.0","03:00.0")[role]
                log.write(f"[p45-budget] worker={role} pci={pci} paths=8 bounces=7 rate=1 game_frame=1 trace_frame=1\n".encode())
            if env.get("SB4_P3"):
                log.write(b"[p3-ready]\n[p3-bridge]\n[p41-dma]\n")
            if "--frame-log" in cmd:
                file = Path(cmd[cmd.index("--frame-log")+1])
                file.write_text("shown,game_frame,blended,cpu_us,gpu_us,present_us,wait_us,start_us,end_us\n1,550,0,10,10,0,0,0,100\n")
                log.write(b"[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution 1920x1080, 1x MSAA, presenting Some(MAILBOX)\n[trace] frame 1: traced from here on\nstopping after the requested time\n")
                return subprocess.CompletedProcess(cmd,2)
            return subprocess.CompletedProcess(cmd,0)

        args = app.parse(["cpu","--paths","8","--bounces","7",*flags.split()])
        with mock.patch.object(subprocess,"run",side_effect=process), contextlib.redirect_stdout(io.StringIO()):
            app.launch(args)
        self.assertIn("path_tracing_bounces = 4", (root/"runs/cpu/settings.toml").read_text())
        self.assertEqual(calls[-1][1]["SB4_PT_PATHS"], "8")
        self.assertEqual(calls[-1][1]["SB4_P4_BOUNCES"], "7")
        return calls

    def test_script_high_budget(self):
        calls = self.simulated("--require-dual --adaptive --local-worker --route title")
        cmd, env = calls[0]
        self.assertIn("--frame-log",cmd)
        self.assertEqual((env["SB4_ADAPTIVE"],env["SB4_LOCAL_WORKER"]),("1","1"))

    def test_retry_uses_no_worker_flags_and_keeps_budget(self):
        calls = self.simulated("--mgpu --adaptive --local-worker", retry=True)
        self.assertEqual(len(calls), 2)
        cmd, env = calls[1]
        self.assertEqual(Path(cmd[cmd.index("--nand")+1]).parts[-2:], ("p4next-play-data","nand"))
        self.assertIn("--no-mods",cmd)
        for key in ("SB4_ADAPTIVE", "SB4_LOCAL_WORKER", "SB4_P3", "SB4_P41_MODE"):
            self.assertNotIn(key,env)


if __name__ == "__main__":
    unittest.main()
