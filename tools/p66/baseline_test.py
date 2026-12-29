"""Synthetic clocks and draw linkage only. No graphics API or executable."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("_p66_baseline",Path(__file__).with_name("baseline.py"))
b = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b)


def raw(end, gpu=12, swap=3, shown=1):
    return dict(game_frame=4800,shown=shown,start_us=123,end_us=132,gpu_end_us=end,
                gpu_us=gpu,image_wait_us=swap,cpu_us=4,wait_us=1,present_us=1,blend_us=3,
                draws=20,pipeline_us=1,upload_bytes=0)


class Baseline(unittest.TestCase):
    def test_outer_gap_uses_image_wait_and_immediate_unshown_predecessor(self):
        a = b.frame(0,raw(500),None)
        hidden = b.frame(1,raw(522,shown=0),a)
        c = b.frame(2,raw(538),hidden)
        self.assertEqual((hidden["gpu_outer_gap_us"],c["gpu_outer_gap_us"]),(7,1))
        with self.assertRaises(ValueError):
            b.frame(2,raw(538),a)
        with self.assertRaises(ValueError):
            b.frame(1,raw(504),a)
        self.assertNotIn("gpu_completion_us",b.frame(2,raw(538),None))

    def test_counter_wrap_and_full_timestamp_precision(self):
        self.assertEqual(b.delta((1<<36)-60,140,36,1),.2)
        end = 1_798_549_291_008_443
        self.assertEqual(b.end_distance(end*1000-1,end,64,1.),.001)
        self.assertAlmostEqual(b.end_distance((1<<36)-55,0,36,1.),.055)
        self.assertEqual(b.end_distance(999,1,36,2.),-.998)
        with self.assertRaises(ValueError):
            b.delta(1,0,64,1.)

    def test_primary_scope_is_not_reconstructed_on_worker_clock(self):
        d = dict(b.frame(0,raw(1000),None),trace=5)
        m = dict(worker=0,trace_frame=5,bits=64,period_ns=1,
                 tick0=990000,tick1=995000,tick2=996000,local_us=5,tail_us=1)
        b.attach(d,"p3-timing",m)
        self.assertEqual((d["primary_before_p3_us"],d["primary_after_p3_us"]),(5.,4.))
        b.attach(d,"p3-timing",dict(m,worker=1,tick0=50,tick1=5050,tick2=6050))
        self.assertNotIn("worker_before_p3_us",d)
        with self.assertRaises(ValueError):
            b.attach(dict(d),"p3-timing",m)
        with self.assertRaises(ValueError):
            b.attach(dict(d),"p3-timing",dict(m,tick2=1000001))
        with self.assertRaises(ValueError):
            b.attach(dict(d),"p3-timing",dict(m,trace_frame=6))

    def test_each_segment_excludes_between_dispatch_time(self):
        row = dict(worker=1,trace_frame=2,segments=4,bits=64,period_ns=1000.,
                   bounce_ticks="0,6,9,13,16,19,23,24",bounce_us="14.0")
        d = dict(trace=2,game_frame=11)
        b.attach(d,"p41-dma",row)
        self.assertEqual(d["worker_dispatch_us"],14.)
        self.assertEqual(d["worker_inter_band_us"],10.)
        self.assertEqual([d[f"worker_bounce_{i}_us"] for i in range(4)],[6,4,3,1])
        for bad in (dict(row,segments=3),dict(row,bounce_us=13),dict(row,worker=0)):
            with self.assertRaises(ValueError):
                b.attach(dict(trace=2,game_frame=11),"p41-dma",bad)

    def test_host_accounting_overlapping_submit_and_ready(self):
        d = dict(game_frame=5000,cpu_us=2000.)
        r = dict(game_frame=5000,trace_frame=10,split=45,bytes=1000,merge_submit_us=1000,
                 ready_wait_us=800,consume_wait_us=50,host_wait_us=850)
        b.bridge(d,r)
        self.assertEqual((d["cpu_ex_host_wait_us"],d["merge_other_us"]),(1150.,200.))
        with self.assertRaises(ValueError):
            b.bridge(dict(game_frame=5000,cpu_us=3000),dict(r,host_wait_us=1000))

    def test_limited_window_counts_logic_and_real_present_separately(self):
        stamps = [500,600,700,800]
        shown = [dict(game_frame=i+4500,stamp_us=s,trace=i,reused=0,interpolated=0)
                 for i,s in enumerate(stamps)]
        result = b.live_window(shown,shown,[499,500,700,899,900],400)
        self.assertEqual(result["logic"]["count"],3)
        self.assertEqual(result["counts"]["traced"],4)
        self.assertEqual(result["longest_noninterpolated_run"],4)
        self.assertEqual(result["counts"]["interpolated"],0)

    def test_nearest_ranks_and_paired_corr(self):
        d = b.dist(range(1,101))
        self.assertEqual((d["p50"],d["p95"],d["p99"]),(50,95,99))
        rows = [dict(gpu_completion_us=i,draws=101-i) for i in range(1,101)]
        out = b.associations(rows,"gpu_completion_us")
        self.assertEqual(out["features"]["draws"]["pearson"],-1)
        self.assertEqual(out["features"]["draws"]["at_or_above_p95_mean"],3.5)

    def test_pacing_deadline_history_median_floor_and_max_period(self):
        def waits(leads):
            return b.predicted_hold(dict(game_frame=i,due_us=100_000+v,received_us=100_000)
                                    for i,v in enumerate(leads))
        self.assertEqual(waits([-30_000]*2+[0]*118)[119],8_000)
        self.assertEqual(waits([-7_000]*2+[0]*118)[119],7_000)
        self.assertEqual(waits([-7_000]*2+[0]*119)[120],0)
        self.assertEqual(waits([0]*120+[150_000])[120],50_000)

    def test_model_excludes_interpolation_and_pacing_changes(self):
        w = dict(first_game=4500,last_game=5000,counts=dict(interpolated=1))
        event = dict(after_game=4000,message="one picture of a game frame is all")
        self.assertFalse(b.pacing_model({},[],w,[event])["applicable"])
        self.assertFalse(b.pacing_model({},[],w,[event,dict(after_game=4700)])["applicable"])

    @staticmethod
    def probe(mode):
        # Two eligible releases, a recovery into interpolation, and one
        # following record at the exclusive runtime boundary. CSV and P5
        # epochs intentionally differ and only intervals should be compared.
        lines, arrivals = [], {}
        for g in (1,2,3,4):
            eligible = int(g<=2)
            planned = 0 if g==1 else 500
            applied = 0 if eligible and mode=="immediate" else planned
            held, elapsed = int(applied>0), applied+12
            t = g*10_000
            arrivals[g] = dict(game_frame=g,due_us=t+planned,received_us=t,at_us=t+elapsed+20)
            lines.append(f"[p66-pace] game_frame={g} mode={mode} behind={eligible} "
                         f"interpolating=1 fast=0 fixed=0 frozen=0 due=1 eligible={eligible} "
                         f"planned_us={planned} applied_us={applied} received_us={t+123456-elapsed} "
                         f"release_us={t+123456} actual_us={elapsed} held={held} held_us={applied} "
                         "split=0 modal=0 minimized=0 show=1 vr=0")
        return lines,arrivals,dict(start_us=133456,end_exclusive_us=163456),mode

    def test_release_probe_recovers_mid_window(self):
        for mode in ("observe","immediate"):
            result = b.verify_probe(*self.probe(mode))
            self.assertEqual(result["all"]["n"],3)
            self.assertEqual(result["eligible"]["held_frames"],int(mode=="observe"))
            self.assertEqual(result["other"]["times"]["applied_us"]["mean"],500)
            self.assertEqual(result["transitions"],[dict(game_frame=3,behind=0)])
            self.assertEqual(result["all"]["times"]["release_to_arrival_us"]["mean"],20)

    def test_applied_actual_held_and_deadline_tampering(self):
        for before,after in [("held_us=500","held_us=513"),("applied_us=500","applied_us=0"),
                             ("actual_us=512","actual_us=500"),("held=1","held=0")]:
            args = self.probe("observe")
            args[0][1] = args[0][1].replace(before,after)
            with self.subTest(field=before),self.assertRaises(ValueError):
                b.verify_probe(*args)
        args = self.probe("immediate")
        args[1][2]["due_us"]+=10
        with self.assertRaises(ValueError):
            b.verify_probe(*args)


if __name__=="__main__":
    unittest.main()
