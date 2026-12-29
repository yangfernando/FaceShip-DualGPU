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
        self.assertIn("p61-play-data",run.profile_path().parts)
        self.assertTrue(a.opaque and a.pair)
        self.assertEqual(a.secondary,1)

    def test_layers(self):
        for line,expected in [("--mgpu",(True,True)),("--mgpu --no-balance",(False,True)),
            ("--mgpu --segments 64",(True,False)),("--mgpu --bands --segments 32",(True,True)),
            ("--mgpu --no-adaptive",(False,False)),("--single",(False,False))]:
            a=run.parse(line.split())
            self.assertEqual((a.balance,a.bands),expected)
        for line in ("--mgpu --no-adaptive --balance","--single --bands","--mgpu --bands --segments 2"):
            with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(line.split())

    def test_codec(self):
        for line,value in [("--single",False),("--mgpu --compress",True),("--mgpu --no-compress",False),
                          ("--mgpu --no-early",False),("--mgpu --no-adaptive --compress",True)]:
            self.assertEqual(run.parse(line.split()).compress,value)
        for args in ("--single --compress","--mgpu --no-early --compress","--mgpu --transfer primary --compress"):
            with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(args.split())

    def test_hybrid(self):
        for args,expected in [("--mgpu --hybrid",(True,True)),("--mgpu --compress --no-hybrid",(True,False)),
                              ("--mgpu --no-compress",(False,False)),("--single",(False,False))]:
            a=run.parse(args.split())
            self.assertEqual((a.compress,a.hybrid),expected)
        with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
            run.parse("--mgpu --hybrid --no-compress".split())

    def test_pruning(self):
        for line,expected in [("--mgpu",(True,True)),("--mgpu --no-scene",(False,True)),
                              ("--require-dual --no-raster",(True,False)),("--single",(False,False)),
                              ("--mgpu --no-raster --no-scene",(False,False))]:
            a=run.parse(line.split())
            self.assertEqual((a.scene,a.raster),expected)
        for line in ("--single --scene","--single --raster","--mgpu --raster --no-direct --no-local-worker"):
            with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(line.split())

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

    def test_partition_scan(self):
        a=argparse.Namespace(split=54,variants=["o16@44","ao16","to16@48"])
        self.assertEqual(compare.order(a),[(44,"o16@44"),(54,"ao16"),(48,"to16@48"),(54,"single")])

    def test_soak(self):
        a=run.parse("--require-dual --route cove --soak".split())
        self.assertTrue(a.adaptive and a.interpolate and a.compact and a.soak)
        self.assertEqual((a.width,a.paths,a.bounces,a.seconds),(3840,4,4,280))
