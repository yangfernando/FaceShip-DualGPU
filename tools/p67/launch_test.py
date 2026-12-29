"""Launcher defaults and controls. These tests never launch the renderer."""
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
    def test_native(self):
        with patch.object(run,"read_profile",return_value=run.DEFAULT_PROFILE.copy()):
            a=run.parse(["--profile"])
        self.assertTrue(a.early and a.direct and a.local_worker and a.mgpu and a.adaptive)
        self.assertFalse(a.legacy)
        self.assertEqual((a.width,a.paths,a.bounces,a.rate,a.split),(3840,4,4,1,54))
        self.assertEqual((a.compact,a.segments,a.pace),(True,16,"native"))
        g=tomllib.loads(run.settings(a))["graphics"]
        self.assertEqual((g["upscaler"],g["frame_generation"],g["frame_interpolation"]),("off","off",True))
        self.assertEqual(run.p5.EXE,run.EXE)
        self.assertIn("p67-play-data",run.profile_path().parts)
        self.assertTrue(a.opaque and a.pair)
        self.assertEqual(a.secondary,1)

    def test_controls(self):
        for args in ("--single","--mgpu --no-direct --no-adaptive"):
            a=run.parse(args.split())
            self.assertFalse(a.compact or a.direct or a.adaptive)
            self.assertEqual(a.segments,1)
        for args in ("--single --compact","--mgpu --segments 3","--mgpu --early --rate 2",
                     "--mgpu --no-direct --segments 2","--single --soak","--mgpu --fg 2","--upscale dlss"):
            with self.subTest(args=args),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(args.split())
        a=run.parse("--require-dual --segments 1 --no-compact --no-opaque --pace legacy".split())
        self.assertFalse(a.pair or a.opaque)
        self.assertEqual((a.compact,a.segments,a.pace),(False,1,"legacy"))

    def test_mode_guards(self):
        for args in ("--single --pair","--require-dual --pace legacy --pair",
                     "--mgpu --secondary 3","--mgpu --no-direct --opaque",
                     "--require-dual --route cove --motion-audit"):
            with self.subTest(args=args),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(args.split())
        a=run.parse("--require-dual --route cove --motion-audit --frames 6184".split())
        self.assertTrue(a.motion_audit and a.opaque and not a.interpolate)

    def test_benchmark(self):
        a=argparse.Namespace(split=54,variants=["s1","c16","as1","ac16"])
        self.assertEqual(compare.order(a),[(54,m) for m in a.variants+["single"]])

    def test_soak(self):
        a=run.parse("--require-dual --route cove --soak".split())
        self.assertTrue(a.adaptive and a.interpolate and a.compact and a.soak)
        self.assertEqual((a.width,a.paths,a.bounces,a.seconds),(3840,4,4,280))
