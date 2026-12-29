import argparse,contextlib,io,tomllib,unittest
from unittest.mock import patch
def setUpModule():
    global run, compare
    import run, compare

class Launch(unittest.TestCase):
    def test_native(self):
        with patch.object(run,"read_profile",return_value=run.DEFAULT_PROFILE.copy()):
            a=run.parse(["--profile"])
        self.assertTrue(a.early and a.direct and a.local_worker and a.mgpu)
        self.assertFalse(a.adaptive)
        self.assertEqual((a.width,a.paths,a.bounces,a.rate,a.split),(3840,4,4,1,54))
        g=tomllib.loads(run.settings(a))["graphics"]
        self.assertEqual((g["upscaler"],g["frame_generation"],g["frame_interpolation"]),("off","off",True))
        self.assertEqual(run.p5.EXE,run.EXE)
        self.assertIn("p63-play-data",run.profile_path().parts)

    def test_controls(self):
        for args in ("--single","--mgpu --no-early","--mgpu --no-direct","--mgpu --transfer serial","--mgpu --transfer primary"):
            self.assertFalse(run.parse(args.split()).early)
        for args in ("--single --early","--mgpu --early --rate 2","--mgpu --early --no-direct",
                     "--mgpu --transfer primary --early","--mgpu --fg 2","--upscale dlss"):
            with self.subTest(args=args),contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                run.parse(args.split())

    def test_stage_order(self):
        a=argparse.Namespace(cuts=[56,54,58],reorder=False)
        self.assertEqual(compare.order(a),[(56,"p62"),(56,"p63"),(54,"p63"),(54,"p62"),
                (58,"p62"),(58,"p63"),(56,"single_split"),(54,"single_split"),(58,"single_split")])
        a.reorder=True
        self.assertEqual(compare.order(a)[:2],[(56,"p63"),(56,"p62")])
