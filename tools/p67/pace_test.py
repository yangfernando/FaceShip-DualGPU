"""Offline tests, run with python -B tools/p67/pace_test.py."""
from pathlib import Path
import unittest

import pace


def event(**changes):
    row = dict(game_frame=1, mode="native", behind=1, fitting=1, interpolating=1, fast=0,
               fixed=0, frozen=0, due=1, native=1, paused=0, split=0, modal=0, minimized=0,
               show=1, vr=0, limited=0, eligible=1, applied=1, planned_us=4000, applied_us=0,
               received_us=100, release_us=106, actual_us=6, held=0, held_us=0, seq=1,
               eligible_total=1, applied_total=1, saved_total_us=4000)
    row.update(changes)
    return "[p67-pace] " + " ".join(f"{k}={v}" for k,v in row.items())


class TestPace(unittest.TestCase):
    def test_paired_transition(self):
        middle = event(game_frame=2,seq=2,fitting=2,eligible=0,applied=0,
                       received_us=16500,release_us=20600,actual_us=4100,
                       held=2,held_us=4090,applied_us=4000)
        end = event(game_frame=3,seq=3,behind=0,fitting=2,eligible=0,applied=0,
                    received_us=33000,release_us=37040,actual_us=4040,
                    held=1,held_us=4035,applied_us=4000)
        result = pace.verify([event(),middle,end])
        self.assertEqual(result["observed_held"],2)
        self.assertEqual(result["observed_transitions"],1)
        self.assertEqual(result["applied"],1)
        self.assertEqual(result["planned_wait_removed_us"],4000)

    def test_no_bypass_when_blocked(self):
        for flag in pace.REQUIRED+pace.BLOCKED+("fitting",):
            with self.subTest(flag=flag):
                disabled = {flag:int(flag in pace.BLOCKED)}
                self.assertRaises(ValueError,pace.parse,event(**disabled))
                normal = event(**disabled,applied=0,eligible=0,eligible_total=0,
                               applied_total=0,saved_total_us=0,applied_us=4000)
                self.assertEqual(pace.verify([normal])["applied"],0)

    def test_legacy_and_counters(self):
        old = event(mode="legacy",applied=0,applied_us=4000,actual_us=4010,release_us=4110,
                    held=1,held_us=4000,applied_total=0,saved_total_us=0)
        self.assertEqual(pace.verify(old,"legacy")["planned_wait_removed_us"],0)
        self.assertRaises(ValueError,pace.verify,[old],"native")
        for bad in (event(applied_total=0),event(saved_total_us=3999),event(held=1),
                    event(held_us=10),event(eligible=0),event(seq=2)):
            self.assertRaises(ValueError,pace.verify,[bad])

    def test_sampled_counts_and_incomplete_logs(self):
        later = event(seq=120,game_frame=120,received_us=1999000,release_us=1999006,
                      applied_total=70,eligible_total=70,saved_total_us=280000)
        sample = ["[other] ignored",event(),later]
        self.assertEqual(pace.verify(sample,detailed=False)["applied"],70)
        self.assertRaises(ValueError,pace.verify,sample)
        self.assertRaises(ValueError,pace.verify,[event(),event()])
        self.assertRaises(ValueError,pace.verify,[])

    def test_preserve_upstream_estimator_and_caps(self):
        source = Path(__file__).resolve().parents[2]/"build/p64/src/crates/render/src/window/mod.rs"
        if not source.is_file():
            self.skipTest("local generated P6.4 reference unavailable")
        before = source.read_text(encoding="utf-8")
        after = pace.transform(before)
        for key in ("fn start_time(", "fn keep_up(", "fn due("):
            body = before[before.index(key):].split("\n    }",1)[0]
            self.assertIn(body,after)
        self.assertEqual(after.count("self.pace.start_time(&frame, received)"),1)
        self.assertEqual(after.count("self.pace.p67.release("),1)
        self.assertRaises(ValueError,pace.transform,after)


if __name__=="__main__":
    unittest.main()
