"""P5 CPU-only profile, launch and evidence tests. No Vulkan process is started."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location("_p5_test_" + name, HERE/(name+".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


prior = sys.modules.get("build")
paths = sys.path.copy()
try:
    sys.modules["build"] = module("build")
    app = module("run")
finally:
    sys.path[:] = paths
    if prior is None:
        sys.modules.pop("build", None)
    else:
        sys.modules["build"] = prior


PROFILE = "mode=single\nsplit=63\nadaptive=1\npaths=3\nbounces=8\n"
DOL = "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281"


def evidence(a,dual=False):
    mode = {"off":"off","dlss":"sr","rr":"rr"}[a.upscale]
    on = int(a.fg>0)
    interp = int(not on and (a.route=="play" or a.interpolate))
    iw,ih = app.input_size(a,a.width,a.height)
    lines = [f"[p5-clock] nominal_hz=60 refresh_hz=144 interpolate={interp} fg={on} budget_hz={a.native_hz or 144}"]
    for role in ([1,0] if dual else [0]):
        pci = ("01:00.0","03:00.0")[role]
        kit = "dlss" if not role and mode!="off" else "off"
        lines += [f"[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution {iw}x{ih}, 1x MSAA, presenting {'None' if role else 'Some(MAILBOX)'}",
                  f"[p5-kit] worker={role} pci={pci} requested={'off' if role else mode} backend={kit} rr_supported={int(kit=='dlss')}",
                  f"[p45-budget] worker={role} pci={pci} paths={a.paths} bounces={a.bounces} rate={a.rate} game_frame=1 trace_frame=1"]
    if on:
        lines.append(f"[p5-fg] requested={a.fg} max_generated=3 configured={a.fg}")
    for n in range(1,5):
        lines += [f"[p5-logic] seq={n} us={n*16667}",
                  f"[p5-present] seq={n} us={n*16667+10} game_frame={n} picture={n} t=-1.000000000 interpolated=0 traced=1 reused=0 fg={on} armed={on} reported={a.fg} status=0"]
        if mode!="off":
            lines.append(f"[p5-dlss] worker=0 pci=01:00.0 game_frame={n} requested={mode} actual={mode} input_width={iw} input_height={ih} output_width={a.width} output_height={a.height} guides={int(mode=='rr')} reset=0 traced=1")
    if dual:
        lines.extend(["[p3-ready]","[p3-bridge]","[p41-dma]"])
    return "\n".join(lines)+"\n"


def verify(a,log,dual=False):
    result = dict(dual=dual,**app.baseline.trace_report(log))
    app.verify_runtime(log,a,result)
    return result["actual"]


class P5(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        build = root/"build"
        build.mkdir()
        (root/"runs").mkdir()
        self.folder = root/"runs/cpu"
        exe = build/"target/release/sb4-game.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"synthetic placeholder")
        (build/"manifest.json").write_text(json.dumps({"exe":app.digest(exe)}))
        stack.enter_context(mock.patch.multiple(app, ROOT=root, BUILD=build, EXE=exe))
        stack.enter_context(mock.patch.object(app.baseline,"check_disc",return_value={"dol_sha256":DOL}))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.execute = stack.enter_context(mock.patch.object(subprocess,"run",side_effect=AssertionError("unexpected process")))
        self.profile = app.profile_path()
        self.profile.parent.mkdir()

    def test_profile_precedence(self):
        a = app.parse(["--profile"])
        self.assertEqual((a.dual,a.split,a.adaptive,a.paths,a.bounces,a.local_worker),(True,56,True,4,4,True))
        self.assertEqual((a.width,a.height,a.fg),(3840,2160,0))
        self.assertIn("1920x1080",app.window_args([],a))
        self.assertEqual(app.parse(["--profile","--width","1280"]).height,720)
        self.assertEqual(app.parse(["--route","title","--profile"]).width,1920)
        self.profile.write_text(PROFILE,encoding="utf-8-sig")
        a = app.parse(["--profile"])
        self.assertEqual((a.single,a.split,a.adaptive,a.paths,a.bounces,a.local_worker),(True,0,False,3,8,False))
        a = app.parse("--profile --require-dual --paths 7 --no-adaptive --no-local-worker".split())
        self.assertEqual((a.require_dual,a.split,a.adaptive,a.paths,a.bounces,a.local_worker),(True,63,False,7,8,False))
        self.assertFalse(app.parse(["--single","--profile"]).dual)
        self.assertEqual(app.parse(["--single"]).paths,1)

    def test_script_ignores_corrupt_profile(self):
        for bad in (PROFILE.replace("63","100"), PROFILE.replace("3\nbounces","9\nbounces"),
                    PROFILE+"mode=single\n", PROFILE.replace("single","dual"), "paths=1\n"):
            self.profile.write_text(bad)
            with self.assertRaises(ValueError):
                app.parse(["--profile"])
            a = app.parse("--route title --profile".split())
            self.assertFalse(a.profile or a.dual)

    def test_resolution_and_upscale_settings(self):
        a = app.parse("--height 2160".split())
        self.assertEqual(a.width,3840)
        self.assertIn("1920x1080",app.window_args([],a))
        self.assertEqual(tomllib.loads(app.settings(a))["graphics"]["internal_resolution"],"2160p")
        a = app.parse("--width 2560 --upscale dlss --quality balanced --fg 3 --borderless".split())
        self.assertNotIn("--window",app.window_args([],a))
        self.assertEqual(app.input_size(a,a.width,a.height),(1506,848))
        options = tomllib.loads(app.settings(a))
        self.assertEqual(options["display"]["window_mode"],"borderless")
        gfx = options["graphics"]
        self.assertEqual((gfx["upscaler"],gfx["upscale_quality"],gfx["frame_generation"],gfx["reflex"]),
                         ("dlss","balanced","dlss","on"))
        self.assertFalse(gfx["frame_interpolation"] or gfx["ray_reconstruction"])

    def test_incompatible_flags(self):
        for flags in ("--width 3840 --height 1080","--fg 2","--upscale rr --rate 2",
                      "--upscale dlss --fg 3 --interpolate","--native-hz 60","--single --adaptive",
                      "--route title --native-hz 120","--fg 2 --upscale dlss --native-hz 120"):
            with self.subTest(flags=flags), self.assertRaises(SystemExit):
                app.parse(flags.split())

    def test_foreground_borderless_and_background_defaults(self):
        cmd = ["game","--window","1280x720","--background","--frame-log","frames.csv"]
        a = app.parse("--route title --foreground --borderless --width 3840 --upscale dlss".split())
        actual = app.window_args(cmd,a)
        self.assertNotIn("--window",actual)
        self.assertNotIn("--background",actual)
        self.assertEqual(tomllib.loads(app.settings(a))["display"]["window_mode"],"borderless")
        background = app.window_args(cmd,app.parse("--route title --width 1280".split()))
        self.assertIn("--window",background)
        self.assertIn("--background",background)

    def test_no_extra_frame_has_specific_failure(self):
        a = app.parse("--upscale rr --fg 4".split())
        with self.assertRaisesRegex(ValueError,"每次只报告 1 幅画面"):
            verify(a,evidence(a).replace("reported=4","reported=1"))

    def test_native_interpolation_budget(self):
        a = app.parse("--native-hz 120".split())
        data = evidence(a)
        self.assertAlmostEqual(verify(a,data)["logic_hz"],60,places=2)
        with self.assertRaisesRegex(ValueError,"budget"):
            verify(a,data.replace("budget_hz=120","budget_hz=144"))

    def test_missing_kit_fails_before_process(self):
        with self.assertRaisesRegex(ValueError,"sl.dlss_g.dll"):
            app.launch(app.parse("cpu --upscale rr --fg 2".split()))
        self.execute.assert_not_called()
        self.assertFalse(json.loads((self.folder/"report.json").read_text())["passed"])
        self.assertEqual(app.check_kit(app.parse([])),{})

    def test_rr_and_worker_evidence(self):
        a = app.parse("--require-dual --upscale rr".split())
        log = evidence(a,True)
        result = verify(a,log,True)
        self.assertEqual(result["dimensions"],[(1280,720,1920,1080)])
        self.assertEqual(result["dlss_traced"],4)
        self.assertAlmostEqual(result["recent"]["logic_hz"],60,places=2)
        for old,new in (("actual=rr","actual=sr"),("guides=1","guides=0"),
                        ("backend=off","backend=dlss"),("input_height=720","input_height=540"),
                        ("seq=3","seq=2"),("nominal_hz=60","nominal_hz=30")):
            with self.subTest(old=old), self.assertRaises(ValueError):
                verify(a,log.replace(old,new),True)

    def test_fg_needs_real_pictures(self):
        for n in (2,3,4):
            a = app.parse(["--upscale","dlss","--fg",str(n)])
            log = evidence(a)
            self.assertEqual(verify(a,log)["fg_reported_per_valid"],n)
            for old,new in ((f"reported={n}","reported=1"), ("status=0","status=1"),
                            ("max_generated=3","max_generated=0"), ("armed=1","armed=0")):
                with self.subTest(n=n,old=old), self.assertRaises(ValueError):
                    verify(a,log.replace(old,new))

    def test_profile_retained_on_dual_retry(self):
        a = app.parse(["cpu","--profile"])
        calls = []

        def fake(cmd, **kwargs):
            calls.append((cmd,kwargs["env"]))
            if len(calls)==1:
                kwargs["stdout"].write(b"[p3-error] startup no worker\n")
                return subprocess.CompletedProcess(cmd,1)
            kwargs["stdout"].write(evidence(a).encode())
            return subprocess.CompletedProcess(cmd,0)

        self.execute.side_effect = fake
        with mock.patch.object(app,"preflight",return_value={}):
            app.launch(a)
        self.assertEqual(len(calls),2)
        cmd, env = calls[1]
        self.assertEqual(Path(env["SB4_P5_PROFILE"]),self.profile)
        self.assertEqual(env["SB4_P5_PREF_MODE"],"mgpu")
        self.assertEqual(env["SB4_P5_PREF_ADAPTIVE"],"1")
        self.assertEqual(env["SB4_P5_PREF_SPLIT"],"56")
        self.assertEqual(Path(cmd[cmd.index("--nand")+1]),self.profile.parent/"nand")
        self.assertNotIn("SB4_ADAPTIVE",env)
        self.assertNotIn("SB4_LOCAL_WORKER",env)
        result = json.loads((self.folder/"report.json").read_text())
        self.assertTrue(result["passed"] and result["fallback"])
        self.assertFalse(result["dual"])
        self.assertTrue(result["pt_observed"])
        self.assertEqual(result["actual"]["traced"],4)
        self.assertEqual(result["budget"]["workers"],[0])

    def test_native_fallback_needs_actual_traces(self):
        a = app.parse("--profile --mgpu --fail-probe".split())
        with self.assertRaisesRegex(ValueError,"path-traced"):
            verify(a,evidence(a).replace("traced=1","traced=0"))

    def test_debug_sets_only_child_flag_and_preserves_no_fg(self):
        a = app.parse("cpu --profile --mgpu --fail-probe --upscale dlss --dlss-debug".split())
        b = app.parse("cpu --profile --mgpu --fail-probe --upscale dlss".split())
        self.assertEqual(app.settings(a),app.settings(b))
        def fake(cmd, **kwargs):
            self.assertEqual(kwargs["env"]["SB4_P5_DLSS_DEBUG"],"1")
            self.assertEqual(kwargs["env"]["SB4_P5_FG"],"0")
            self.assertNotIn("SB4_P3",kwargs["env"])
            kwargs["stdout"].write(evidence(a).encode())
            return subprocess.CompletedProcess(cmd,0)
        self.execute.side_effect = fake
        with mock.patch.object(app,"check_kit",return_value={"synthetic":"test"}):
            app.launch(a)
        self.assertEqual(self.execute.call_count,1)
        result = json.loads((self.folder/"report.json").read_text())
        self.assertTrue(result["passed"] and result["fallback"] and result["pt_observed"])
        self.assertFalse(result["dual"])

    def test_strict_preflight_rejects_worker(self):
        a = app.parse("cpu --profile --require-dual --fail-probe".split())
        with self.assertRaisesRegex(ValueError,"strict preflight"):
            app.launch(a)
        self.execute.assert_not_called()


if __name__ == "__main__":
    unittest.main()
