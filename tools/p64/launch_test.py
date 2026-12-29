"""Launcher and benchmark controls for P6.4."""
import argparse
import contextlib
import io
import tomllib
import unittest
from unittest.mock import patch


def setUpModule():
    global run, compare
    import run, compare


class Launcher(unittest.TestCase):
    def test_default_native_profile(self):
        with patch.object(run,"read_profile",return_value=run.DEFAULT_PROFILE.copy()):
            a=run.parse(["--profile"])
        self.assertTrue(a.early and a.direct and a.local_worker and a.mgpu and a.adaptive)
        self.assertFalse(a.legacy)
        self.assertEqual((a.width,a.paths,a.bounces,a.rate,a.split),(3840,4,4,1,54))
        g=tomllib.loads(run.settings(a))["graphics"]
        self.assertEqual((g["upscaler"],g["frame_generation"],g["frame_interpolation"]),("off","off",True))
        self.assertEqual(run.p5.EXE,run.EXE)
        self.assertIn("p64-play-data",run.profile_path().parts)

    def test_controls(self):
        for args in ("--single","--mgpu --no-adaptive","--mgpu --no-early --no-adaptive"):
            self.assertFalse(run.parse(args.split()).adaptive)
        for args in ("--single --adaptive","--mgpu --early --rate 2","--mgpu --no-early --adaptive",
                     "--mgpu --no-adaptive --legacy","--single --legacy","--mgpu --fg 2","--upscale dlss"):
            with self.subTest(args=args),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(args.split())
        a=run.parse("--mgpu --legacy".split())
        self.assertTrue(a.legacy and a.adaptive and a.early)

    def test_preferences(self):
        p=dict(run.DEFAULT_PROFILE,split=59,adaptive=0)
        with patch.object(run,"read_profile",return_value=p):
            self.assertFalse(run.parse(["--profile"]).adaptive)
            self.assertTrue(run.parse(["--profile","--adaptive"]).adaptive)
            self.assertTrue(run.parse(["--profile","--legacy"]).adaptive)
            self.assertEqual(run.parse(["--profile"]).split,59)
            self.assertEqual(run.parse(["--profile","--split","56"]).split,56)
            self.assertFalse(run.parse(["--profile","--single"]).adaptive)

    def test_benchmark(self):
        a=argparse.Namespace(split=54,start=60,reorder=False,draws=10,frame=4000)
        self.assertEqual(compare.order(a),[(54,"fixed"),(54,"legacy"),(60,"offset"),(54,"adaptive"),(54,"single")])
        a.reorder=True
        self.assertEqual(compare.order(a)[0],(54,"adaptive"))
        blocks=[dict(first_row=i*10) for i in range(4)]
        rows=[dict(shown="0",game_frame="4000",gpu_end_us=str(i*12_000+i//10*200_000)) for i in range(40)]
        d=compare.intervals(rows,blocks,a)
        self.assertEqual((d["count"],d["p95_ms"],d["worst_ms"]),(27,12,12))
        rows[18]["shown"]="1"
        with self.assertRaises(ValueError):
            compare.intervals(rows,blocks,a)
