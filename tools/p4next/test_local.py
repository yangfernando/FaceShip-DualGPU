"""CPU-only coverage and audit rejection tests."""
import unittest
from pathlib import Path

import local
from local_check import counts, verify


FIXTURE = """[p4-local] trace_frame=1 game_frame=400 worker=1 pci=03:00.0 enabled=1 width=16 rows=16 rate=2 phase=3 lo=4 hi=8 dense=32 sparse=2 stats=4 primary=34 full=256 direct_stores=0 layer=0 exports=32 bytes=512
[p4-raster] game_frame=400 omitted=2 copies=1 reads_skipped=0 peeks_skipped=9
[p3-dispatch] worker=1 pci=03:00.0 game_frame=400 trace_frame=1 trace_width=8 trace_height=8 worker_lo=4 worker_hi=8 rate=2 phase=3
[p3-bridge] trace_frame=1 game_frame=400 bytes=512
[p4-local-audit] worker=1 trace_frame=1 game_frame=400 dense=32 sparse=2 stats=4 hits=19 openness=410,2,1065353216,1,1,3,0,0
[p4-local-audit] worker=0 trace_frame=1 game_frame=400 dense=0 sparse=0 stats=0 hits=0 openness=410,2,1065353216,1,1,3,0,0
[p2-mirror] complete draws=1 traces=1"""
OPTS = dict(width=16,rate=2,local_worker=True,frames=[400],dual=True)


class Local(unittest.TestCase):
    def test_pixel_coverage(self):
        for w,h in [(1,3), (3,7), (4,8), (9,17), (25,33), (40,19)]:
            for rate in (1,2):
                for phase in range(rate*rate):
                    height = (h+rate-1)//rate
                    for cut in range(1,height):
                        for lo,hi in ((0,cut),(cut,height)):
                            dense = {(x,y) for y in range(h) for x in range(w) if
                                     lo <= y//rate < hi and (y % rate)*rate + x % rate == phase}
                            sparse = {(x,y) for y in range(h) for x in range(w) if x%8==y%8==3}
                            self.assertEqual(counts(w,h,rate,phase,lo,hi),
                                             (len(dense),len(sparse-dense),len(sparse)))

    def test_dispatch_and_openness(self):
        self.assertEqual(verify(FIXTURE, OPTS)["primary_fraction"], 34/256)
        for old,new in (("stats=4","stats=3"),("worker_hi=8","worker_hi=7"),("layer=0","layer=1"),
                        ("hits=19","hits=999"),("openness=410","openness=411"),
                        ("bytes=512","bytes=513"),("draws=1","draws=2"),
                        ("[p4-local-audit] worker=1","[dropped] worker=1")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                verify(FIXTURE.replace(old,new,1), OPTS)

    def test_primary_shader_remains_intact(self):
        old = (Path(__file__).resolve().parents[2] /
               "build/p41/src/crates/render/shaders/pathtrace.wgsl").read_text(encoding="utf-8")
        new = local.shader(old)
        self.assertTrue(new.startswith(old))
        custom = new[len(old):]
        self.assertNotIn("textureStore(", custom)
        self.assertIn("shadow_reach = 0.0;", custom)
        for key in ("lit","seen","rays","sky"):
            self.assertEqual(custom.count("atomicAdd(&openness." + key + ","), 1)


if __name__ == "__main__":
    unittest.main()
