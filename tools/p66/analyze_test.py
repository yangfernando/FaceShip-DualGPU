"""Invariant checks on profiling and attribution, without launching a game."""
import unittest
import analyze as a
import pace_probe


class TestProfile(unittest.TestCase):
    def test_device_wrap(self):
        self.assertAlmostEqual(a.diff(10,(1<<36)-10,36,2.),.04)
        self.assertAlmostEqual(a.diff((1<<36)-10,10,36,2.),-.04)

    def test_gap_cannot_charge_already_overlapped_work(self):
        clock=dict(begin_us=1000,end_us=1000,tick=1_000_000,bits=64,period_ns=1.)
        frame=dict(gpu_end_us=4000,gpu_completion_us=2000,gpu_outer_gap_us=500,gpu_us=1500)
        host=dict(entered_us=1800,worker_begin_us=1920,worker_end_us=2350)
        pace=dict(release_us=1800,planned_us=800,applied_us=800,actual_us=810,held_us=800)
        x=a.render_gap(host,dict(prefix_begin_us=2450),frame,clock,pace)
        self.assertEqual((x["before_renderer"],x["primary_setup"],x["worker_record"],
                          x["primary_record"],x["after_prefix_call"],x["hold_in_gap"]),(0,0,350,100,50,0))

    def test_offset_calibration(self):
        one=dict(begin_us=3000,end_us=3002,tick=9_000_000,bits=64,period_ns=1.)
        self.assertEqual(a.mapped_end(one,9200),3201)
        self.assertEqual(a.mapped_end(one,8100),2101)

    def test_duplicate_queue_entry(self):
        with self.assertRaises(ValueError):
            a.unique({(27,0):True},(27,0),False)

    def test_bad_submit(self):
        with self.assertRaises(ValueError):
            a.pairs({"dma_begin_us":[1,6],"dma_end_us":[5,2]},"dma")

    def test_immediate_noneligible_must_keep_wait(self):
        line=("[p66-pace] game_frame=33 mode=immediate behind=0 interpolating=1 fast=0 fixed=0 frozen=0 "
              "due=1 eligible=0 planned_us=620 applied_us=0 received_us=100 release_us=102 "
              "actual_us=2 held=0 held_us=0 split=0 modal=0 minimized=0 show=1 vr=0")
        with self.assertRaises(ValueError):
            pace_probe.parse(line)
        self.assertEqual(pace_probe.parse(line.replace("behind=0","behind=1").replace("eligible=0","eligible=1"))["actual_us"],2)
