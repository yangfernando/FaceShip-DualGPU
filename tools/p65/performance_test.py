"""CPU-only tests for P6.5 per-snapshot evidence and performance summaries."""
import json
from pathlib import Path
import tempfile
import unittest

import performance as perf


MANIFEST = dict(exe="a"*64,commit="b"*40,pathtrace="c"*64)


def snapshot(route, speed=1.72, confirmed=True):
    return dict(id=route+"-run",route=route,scene=dict(geometry=route,signature=route),
                scene_confirmed=confirmed,speedup=speed,target_met=speed>=perf.TARGET,
                accepted=confirmed and speed>=perf.TARGET)


class PerformanceTests(unittest.TestCase):
    def test_complete_seconds_only(self):
        self.assertIsNone(perf.slowest_second([100,900_000]))
        ends = [0,20_000,40_000,90_000,1_000_000,1_100_000,1_300_000]
        result = perf.slowest_second(ends)
        self.assertEqual((result["completions"],result["after_draw"],result["windows"]),(1,3,4))
        # A completion exactly at t+1s is included. t itself is excluded.
        self.assertEqual(perf.slowest_second([10,1_000_010])["completions"],1)
        with self.assertRaises(ValueError):
            perf.slowest_second([10,10,1_200_000])

    def test_rank(self):
        sample = perf.distribution(range(1,101))
        self.assertEqual(sample, dict(median=50.5,p95=95,p99=99,maximum=100))
        with self.assertRaises(ValueError):
            perf.distribution([1,float("nan")])

    def test_no_cross_map_average_or_missing_scene(self):
        good = [snapshot(name) for name in sorted(perf.ROUTES)]
        self.assertTrue(perf.aggregate(good,MANIFEST)["four_routes_passed"])
        self.assertFalse(perf.aggregate(good[:3],MANIFEST)["four_routes_passed"])
        below = [*good[:3],snapshot(good[3]["route"],1.6499999)]
        out = perf.aggregate(below,MANIFEST)
        self.assertFalse(out["four_routes_passed"])
        self.assertEqual(out["below_target"],[below[-1]["id"]])
        missing = [*good[:3],snapshot(good[3]["route"],1.65,False)]
        out = perf.aggregate(missing,MANIFEST)
        self.assertFalse(out["all_supplied_accepted"])
        self.assertEqual(out["unconfirmed"],[missing[-1]["id"]])
        self.assertEqual(out["below_target"],[])
        with self.assertRaises(ValueError):
            perf.aggregate(good+good,MANIFEST)
        good[1]["scene"] = good[0]["scene"]
        with self.assertRaises(ValueError):
            perf.aggregate(good,MANIFEST)

    def test_proof_cannot_be_reused(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)/"scene.json"
            args = (path,"sky","IslandFleetGalaxy:1@f2620",4000,MANIFEST["exe"],"d"*64)
            self.assertIsNone(perf.proof(*args))
            entry = dict(confirmed=True,route="sky",stage="IslandFleetGalaxy",frame=4000,
                         evidence="Synthetic fixture",exe_sha256=args[-2],log_sha256=args[-1])
            path.write_text(json.dumps(entry),encoding="utf-8")
            self.assertEqual(perf.proof(*args)["attestation"],entry)
            for key,wrong in dict(confirmed=False,route="cove",stage="StarCreekGalaxy",
                                  frame=4001,evidence=" ",exe_sha256="b"*64,log_sha256="e"*64).items():
                with self.subTest(field=key),self.assertRaises(ValueError):
                    path.write_text(json.dumps({**entry,key:wrong}),encoding="utf-8")
                    perf.proof(*args)

    @unittest.skipUnless((perf.RUNS/"p64-fixed-01/comparison.json").is_file()
                         and perf.compare.build.EXE.is_file(),"local P6.4 archive needed")
    def test_existing_archive(self):
        item = perf.evaluate(["p64-fixed-01"])["runs"][0]
        self.assertEqual(item["scene"]["rows"],2160)
        self.assertEqual(item["scene"]["width"],3840)
        a = item["modes"]["adaptive"]
        self.assertEqual(len(a["groups"]),3)
        self.assertEqual(a["intervals"]["count"],537)
        self.assertEqual(a["transport"]["total_bytes"],
                         sum(int(count)*(2160-2160*int(pct)//100)*3840*24
                             for pct,count in a["rows"].items()))
        self.assertIsNone(item["modes"]["single"]["transport"])
        self.assertEqual(item["speedup"],a["median"]/item["modes"]["single"]["median"])


if __name__=="__main__":
    unittest.main()
