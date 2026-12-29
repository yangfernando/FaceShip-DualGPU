"""CPU-only checks. Run with python -B tools/p65/stability_test.py."""
import json
from pathlib import Path
import tempfile
import unittest

import stability as s
from stability_trace import Scheduler


OPTS = dict(split=54,flip=False,reverse=False)


class StabilityTests(unittest.TestCase):
    def test_pacing_intervals_and_suspicious_frames(self):
        pace = s.Pace()
        for i in range(120):
            pace.add(10_000*i,i)
        pace.add(2_210_000,120)
        result = pace.result()
        self.assertEqual(result["gaps_at_least_us"]["1000000"],1)
        self.assertEqual(result["worst_open_second"]["count"],0)
        self.assertEqual(result["longest_intervals"][0]["game_frame"],120)
        self.assertEqual(result["interval_us"]["p99"],10000)
        self.assertEqual(len(result["longest_intervals"]),12)
        self.assertRaises(ValueError,pace.add,0,121)

    def test_bounded_quantiles(self):
        hist = s.Hist()
        for n in range(-50000,50001):
            hist.add(n)
        self.assertLessEqual(len(hist.bins),10001)
        self.assertEqual(hist.result()["p50"],0)
        self.assertEqual(hist.result()["p95"],45000)
        self.assertRaises(ValueError,hist.add,float("nan"))

    def test_controller_cannot_reuse_feedback_after_cut(self):
        policy = Scheduler(OPTS)
        row = dict(trace_frame=1,height=2160,width=3840,reset=1,epoch=1,feedback=0,base=54,flip=0,paths=4,
                   bounces=4,mode=2,rate=1,percent=54,primary_us=0,worker_us=0,tail_us=0,filtered=54)
        policy.expected(1,row)
        policy.ready[1] = (54,(100,110,10,5,0,0))
        policy.expected(2,dict(row,epoch=2))
        self.assertFalse(policy.ready)
        self.assertRaises(ValueError,policy.expected,3,dict(row,reset=0,feedback=1,epoch=2))

    def test_control_whitelist_and_clean_window(self):
        live = s.Live(OPTS,[],[])
        live.chosen = 2730
        live.consume("ctl: shot scene.png asked for at frame 4150",1)
        live.consume("ctl: shot scene.png written, frame 4151",2)
        self.assertRaises(ValueError,live.consume,"ctl: pressed 0x4 at frame 4160",3)
        end = "ctl: shot end.png asked for at frame 15610"
        live.present.add(1_000_000,4500)
        live.present.add(180_999_999,15609)
        self.assertRaises(ValueError,live.consume,end,4)
        live.present.add(181_000_000,15610)
        live.consume(end,5)
        self.assertRaises(ValueError,live.consume,end,6)
        live.consume("ctl: shot end.png written, frame 15611",7)
        self.assertEqual(live.shots["end"]["written"],15611)

    def test_soak_input_sequence(self):
        self.assertEqual(s.soak_inputs("cove")[:4],["--stick","0,0@f4440","--press","A@f4500"])
        self.assertEqual(s.soak_inputs("hub")[-2:],["--press","A@f15300"])
        self.assertEqual(s.soak_inputs("lava").count("--press"),61)
        live = s.Live(OPTS,[],[])
        live.consume("[input] scripted stick at 0,0 from frame 4440",1)
        live.consume("[input] scripted press at frame 4500",2)
        self.assertRaises(ValueError,live.consume,"[input] scripted press at frame 4860",3)
        self.assertEqual(live.presses,[4500])

    def test_no_presentation_without_a_draw_or_missing_logic_tick(self):
        live = s.Live(OPTS,[],[])
        live.consume("[p5-logic] seq=1 us=1",1)
        self.assertRaises(ValueError,live.consume,"[p5-logic] seq=3 us=100",2)
        self.assertRaises(ValueError,live.consume,"[p5-present] seq=1 us=100 game_frame=1",3)

    def test_wrong_shot_and_unconfirmed_route(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name)
            shots = {"scene":dict(frame=4100,written=4101)}
            args = (path,"cove","exe","log",2728,shots)
            self.assertFalse(s.check_scene(*args)["confirmed"])
            (path/"scene.png").write_bytes(b"\x89PNG\r\n\x1a\n" + bytes(200))
            proof = dict(confirmed=True,route="cove",stage=s.STAGES["cove"],frame=4100,
                         evidence="stage evidence",log_sha256="log",exe_sha256="exe")
            for bad in (dict(frame=4200),dict(route="sky"),dict(log_sha256="bad"),dict(image_sha256="wrong")):
                (path/"scene.json").write_text(json.dumps({**proof,**bad}),encoding="utf-8")
                self.assertRaises(ValueError,s.check_scene,*args)
            (path/"scene.json").write_text(json.dumps(proof),encoding="utf-8")
            self.assertTrue(s.check_scene(*args)["confirmed"])

    def test_duplicate_and_orphan_trace(self):
        v = s.TraceVerifier(OPTS,{},lambda *args:None)
        self.assertRaises(ValueError,v.push,"p3-dispatch",dict(trace_frame=1,worker=0),1,None)
        self.assertRaises(ValueError,v.finish)

    @unittest.skipUnless((s.RUNS/"p64-native-01"/"report.json").is_file(), "no recorded live P64 fixture")
    def test_archived_trace_and_presentation_replay(self):
        path = s.RUNS/"p64-native-01"
        plan = s.read(path/"plan.json")
        report = s.read(path/"report.json")
        live = s.replay(path,plan["options"],report,start=100)
        self.assertGreater(live.at["feedback"],10)
        self.assertGreater(live.at["reused"],0)
        self.assertEqual(live.renderer.complete,report["plans"])
        self.assertEqual(live.at["traced"],live.fixed_counts["traced"])
        self.assertRaises(ValueError,live.summary)  # Title cannot prove a warp.


if __name__=="__main__":
    unittest.main()
