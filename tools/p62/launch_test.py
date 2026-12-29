"""Regression tests for the isolated P6.2 launch and readback contract."""
import contextlib
import io
import tomllib
import unittest
from unittest.mock import patch

import run
import check


class Launch(unittest.TestCase):
    def test_native_defaults(self):
        with patch.object(run,"read_profile",return_value=run.DEFAULT_PROFILE.copy()):
            a=run.parse(["--profile"])
        self.assertTrue(a.mgpu and a.direct and a.local_worker and a.adaptive)
        self.assertEqual((a.width,a.rate,a.paths,a.bounces,a.split),(3840,1,4,4,56))
        graphics=tomllib.loads(run.settings(a))["graphics"]
        self.assertEqual((graphics["upscaler"],graphics["frame_generation"]),("off","off"))
        self.assertTrue(graphics["frame_interpolation"])
        self.assertEqual(run.p5.EXE,run.EXE)
        self.assertIn("p62-play-data",run.profile_path().parts)

    def test_single_and_control(self):
        for args in (["--single"],["--mgpu","--no-direct"],["--require-dual","--no-direct","--rate","2"]):
            self.assertFalse(run.parse(args).direct)

    def test_guardrails(self):
        for args in (["--single","--direct"],["--mgpu","--no-local-worker"],["--mgpu","--rate","2"],
                     ["--fg","2"],["--upscale","rr"]):
            with self.subTest(args=args),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(args)

    def test_transfer_matches_live_cut(self):
        row=dict(trace_frame=1,game_frame=250,slot=0,worker_slot=2,primary_slot=1,
                 trace_width=1280,trace_height=720,split_y=403,segments=4,bytes=9738240)
        line=("[p62-transfer] trace_frame=1 game_frame=250 slot=0 worker_f=2 primary_f=1 "
              "lo=403 hi=720 width=1280 height=720 segments=4 planes=3 direct_bytes=3246080 "
              "bounce_bytes=6492160 bytes=9738240")
        opts=dict(direct=True,flip=False)
        check.check_transfers(line,[row],opts)
        for token in ("planes=3","lo=403","worker_f=2","direct_bytes=3246080","trace_frame=1"):
            with self.assertRaises(ValueError):
                check.check_transfers(line.replace(token,token+"1"),[row],opts)
        with self.assertRaises(ValueError):
            check.check_transfers(line,[row],dict(direct=False))
