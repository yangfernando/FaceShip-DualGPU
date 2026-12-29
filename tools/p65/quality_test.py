"""Synthetic P6.5 route/quality rejection tests. No renderer or raw captures needed."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


spec = importlib.util.spec_from_file_location("_p65_quality",Path(__file__).with_name("quality.py"))
q = importlib.util.module_from_spec(spec)
spec.loader.exec_module(q)


def sample():
    pair = dict(changed=0,seam=0,worker_rows_changed=0,primary_rows_changed=0,
                first=None,rmse=0.,max_abs=0.,full_sha256="a"*64,split_sha256="a"*64)
    m = dict(width=3840,rows=2160,trace_width=3840,trace_height=2160,rate=1,phase=0,
             paths=4,bounces=4,full_split_equal=True,direct_equal=True,game_frame=4000,trace_frame=3830)
    p = dict(skipped=2_900_000,retained=100_000,evaluated=3_100_000,written=q.PIXELS//2)
    w = dict(skipped=0,retained=30_000,evaluated=3_030_000,written=q.PIXELS//2)
    tag = dict(game_frame=4000,trace_frame=3830)
    work = dict(**tag,primary=p,worker=w,hits=6_000_000,remote_hits=3_000_000)
    value = dict(passed=True,meta=m,images={k:pair.copy() for k in q.PLANES},
                 hits=work["hits"],worker_hits=work["remote_hits"],
                 counters=[dict(**tag,worker=i,**v) for i,v in enumerate((p,w))])
    return value,work


def transition():
    return "\n".join([
        "[warp] asked for StarCreekGalaxy at frame 2620",
        "[warp] scenario 1 chosen 108 frames after",
        "[p64-plan] trace_frame=2814 game_frame=2984 cut=1 reset=1",
        "[input] scripted stick at 0,1 from frame 3850",
        "[input] scripted hold of 0x800 from frame 4030",
        *[f"[p5-present] game_frame={n} traced=1 reused=0 interpolated=0 fg=0 armed=0 reported=0"
          for n in q.REFERENCE["cove"]]])


class Quality(unittest.TestCase):
    def test_require_complete_native_pairs(self):
        self.assertEqual(len(q.verify_planes(*sample())),7)
        for field in ("paths","bounces","width","trace_height","phase","rate"):
            s,w = sample()
            s["meta"][field]+=1
            with self.subTest(field=field),self.assertRaises(ValueError):
                q.verify_planes(s,w)
        for plane in q.PLANES:
            s,w = sample()
            del s["images"][plane]
            with self.subTest(plane=plane),self.assertRaises(ValueError):
                q.verify_planes(s,w)

    def test_seam_hash_and_interior(self):
        for k,v in (("seam",1),("first",[10,12]),("primary_rows_changed",1),
                    ("worker_rows_changed",1),("max_abs",.001),("split_sha256","b"*64)):
            s,w = sample()
            s["images"]["around"][k]=v
            with self.subTest(field=k),self.assertRaises(ValueError):
                q.verify_planes(s,w)

    def test_counters_independent_and_consistent(self):
        for paired in (False,True):
            s,w = sample()
            s["counters"][0]["skipped"]+=100
            if paired:
                w["primary"]["skipped"]+=100
            with self.assertRaises(ValueError):
                q.verify_planes(s,w)

    def test_scene_specific_reference_and_empty_scene(self):
        ref = q.reference("cove",4200,1564,1507,250455,7_430_000)
        self.assertEqual((ref["draw_delta"],ref["record_delta"],ref["corner_delta"]),(1,1,-18))
        q.reference("hub",3600,817,764,153420,3_000_000)
        for args in (("lava",4200,1564,1507,250455,7_430_000),("cove",4200,1564,1507,250455,100),
                     ("sky",4000,948,906,22413,6_118_317),("hub",3600,817,764,153420,0)):
            with self.subTest(route=args[0]),self.assertRaises(ValueError):
                q.reference(*args)

    def test_ask_and_select_are_insufficient(self):
        text=transition()
        def verify(log):
            return q.verify_transition(log,"cove",q.p5.baseline.warp_report(log,"StarCreekGalaxy:1@f2620"))
        self.assertEqual(verify(text)[0]["game_frame"],2984)
        for before,after in (("cut=1","cut=0"), ("StarCreekGalaxy","IslandFleetGalaxy"),
                             ("hold of 0x800","hold of 0x0"),("scenario 1","scenario 2"),
                             ("traced=1","traced=0"), ("fg=0","fg=1"), ("2984","5000")):
            with self.subTest(before=before),self.assertRaises(ValueError):
                verify(text.replace(before,after))
        with self.assertRaises(ValueError):
            verify(text+"\nctl: stick at 1,1 from frame 4000")

    def test_manual_evidence_binds_game_frame_and_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"scene.json"
            args = (path,"sky","exe","log")
            self.assertIsNone(q.scene_proof(*args))
            proof = dict(route="sky",stage="IslandFleetGalaxy",frame=4000,confirmed=True,
                         evidence="verified screenshot",log_sha256="log",exe_sha256="exe")
            path.write_text(json.dumps(proof),encoding="utf-8")
            self.assertEqual(q.scene_proof(*args)["attestation"],proof)
            for k,v in dict(frame=3050,log_sha256="stale",route="hub",stage="StarCreekGalaxy",
                            exe_sha256="other",confirmed=False,evidence=" ").items():
                path.write_text(json.dumps(dict(proof,**{k:v})),encoding="utf-8")
                with self.subTest(field=k),self.assertRaises(ValueError):
                    q.scene_proof(*args)

    def test_controlled_png_and_legacy_sky(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            self.assertIsNone(q.screenshot(path,dict(env={}),"sky","",None))
            log = ("ctl: reading commands from control.txt (process 123)\n"
                   "ctl: shot scene.png asked for at frame 4157\nctl: shot scene.png written, frame 4157")
            (path/"scene.png").write_bytes(b"\x89PNG\r\n\x1a\n"+bytes(1024))
            (path/"monitor.json").write_text(json.dumps(dict(mode="raw",request_at=4152,
                                                           errors=[],witness=True)),encoding="utf-8")
            def validate(text):
                return q.screenshot(path,dict(env={"SB4_CTL":"control.txt"}),"cove",text,None)
            self.assertEqual(validate(log)["requested_at"],4157)
            for broken in (log.replace("4157","3200"), log+"\nctl: pressed A",log.replace("scene","other")):
                with self.assertRaises(ValueError):
                    validate(broken)


if __name__ == "__main__":
    unittest.main()
