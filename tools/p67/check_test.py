"""CPU-only tests for P6.7 reference coverage, segmentation and soak gates."""
import copy
import csv
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

before = {k:sys.modules.get(k) for k in ("build","check","run","audit","stability_trace")}
paths = sys.path.copy()
spec = importlib.util.spec_from_file_location("_p67_checks",Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def stream(flip=False,compact=True):
    a = dict(frames=[4200],width=17,flip=flip,compact=compact,segments=4)
    rows = []
    for t in (1,2):
        game = 4198+t
        x,y = (0,11) if flip else (11,29)
        prefix = f"trace_frame={t} game_frame={game}"
        for role in (1,0):
            job = check.geometry(17,29,x,y,4,compact,role)
            job.update(worker=role,slot=role,audit=int(t==2),reference=int(t==2 and role==0))
            rows.append(f"[p67-direct] {prefix} "+" ".join(f"{k}={v}" for k,v in job.items()))
            if not role:
                rows.append(f"[p3-bridge] {prefix} width=17 height=29 split=11 reverse={int(flip)} "
                            f"rate=1 bytes={17*(y-x)*24} worker_f=1 primary_f=0")
            rows.append(f"[p3-dispatch] {prefix} worker={role}")
    return rows,a


def sample():
    m = dict(game_frame=4200,trace_frame=1,rate=1,phase=0,rows=2160,width=3840,
             full_split_equal=True,direct_equal=True)
    pair = dict(changed=0,seam=0,worker_rows_changed=0,primary_rows_changed=0,first=None,
                rmse=0.,max_abs=0.,full_sha256="b"*64,split_sha256="b"*64)
    sample = dict(meta=m,passed=True,openness=list(range(8)),hits=100,worker_hits=60,
                  images={p:pair.copy() for p in check.p63.audit.PLANES},counters=[
                      dict(game_frame=4200,trace_frame=1,worker=i,evaluated=v)
                      for i,v in enumerate((46,61))])
    work = dict(game_frame=4200,trace_frame=1,hits=100,remote_hits=60,
                primary=dict(evaluated=46),worker=dict(evaluated=61))
    return dict(samples=[sample],work=[work],summary=dict(traces=3,audited=1),dma=dict(traces=3))


class Check(unittest.TestCase):
    def test_isolated_stability_paths(self):
        self.assertEqual(paths,sys.path)
        for key,obj in before.items():
            self.assertIs(obj,sys.modules.get(key))
        self.assertEqual(check.stability.p64.build.EXE,check.ROOT/"build/p67/target/release/sb4-game.exe")

    def test_all_band_and_probe_edges(self):
        for w,h in ((3,2),(4,7),(9,17),(17,29),(3840,2160)):
            for cut in {1,h//2,h-1}:
                for lo,hi in ((0,cut),(cut,h)):
                    for segments in (1,2,4,8,16):
                        for compact in (True,False):
                            for role in (0,1):
                                r = check.geometry(w,h,lo,hi,segments,compact,role)
                                intervals = [list(map(int,s.split("-"))) for s in r["bands"].split(",")]
                                rows = [y for a,b in intervals for y in range(a,b)]
                                expected = hi-lo if role else h
                                self.assertEqual(rows,list(range((expected+7)//8)))
                                self.assertEqual(len(intervals),min(segments,len(rows)))
                                sparse = len(range(3,w,8))*sum((lo<=y<hi)!=bool(role) for y in range(3,h,8))
                                self.assertEqual(r["sparse"],sparse if role or compact else 0)
                                self.assertEqual(r["dense"],w*(hi-lo) if role else w*h-r["sparse"])

    def test_both_endpoints_and_reference(self):
        for flip in (False,True):
            for compact in (False,True):
                result = check.direct(*stream(flip,compact))
                self.assertEqual((result["traces"],result["references"]),(2,1))
                self.assertEqual(result["primary"]["sparse"]>0,compact)

    def test_raw_controls_and_injected_flags(self):
        opts = dict(opaque=False,segments=4,secondary=8,compact=False,pace="legacy",dual=True,soak=False,trial=False,
                    frames=[4200],direct=True,interpolate=False,local_worker=True,adaptive=True,
                    legacy=False,transfer="both",rate=1,early=True,upscale="off",fg=0,images=False,route="cove")
        flags = dict(SB4_P67="1",SB4_P67_OPAQUE="0",SB4_P67_SECONDARY="8",SB4_P67_SEGMENTS="4",SB4_P67_COMPACT="0",
                     SB4_P67_PACE="legacy",SB4_P67_LOG="1")
        report = dict(pace="legacy",lighting=dict(opaque=False,segments=4,secondary=8,compact=False),requested=opts.copy())
        plan = dict(env=flags,options=opts,exe_sha256="hash",build=dict(exe="hash"))
        self.assertEqual(check.settings(plan,report),opts)
        for key,val in (("SB4_P67_SECONDARY","4"),("SB4_P67_SEGMENTS","8"),("SB4_P67_COMPACT","1"),("SB4_P67_LOG","0"),
                        ("SB4_P67_PACE","native")):
            with self.subTest(key=key),self.assertRaises(ValueError):
                check.settings(dict(plan,env=dict(flags,**{key:val})),report)
        invalid = dict(opts,interpolate=True)
        with self.assertRaises(ValueError):
            check.settings(dict(plan,options=invalid),dict(report,requested=invalid))
        invalid = dict(opts,soak=True,interpolate=True)
        with self.assertRaises(ValueError):
            check.settings(dict(plan,options=invalid),dict(report,requested=invalid))

    def test_actual_deadline_reconstructed_from_csv(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            arrivals=[]
            lines=[]
            for i in range(1,124):
                t = i*10000
                wait = 500 if i==123 else 0
                lines.append(f"[p67-pace] game_frame={i} mode=native behind=1 fitting=1 interpolating=1 "
                             f"fast=0 fixed=0 frozen=0 due=1 native=1 paused=0 split=0 modal=0 minimized=0 "
                             f"show=1 vr=0 limited=0 eligible=1 applied=1 planned_us={wait} applied_us=0 "
                             f"received_us={t} release_us={t+5} actual_us=5 held=0 held_us=0 "
                             f"seq={i} eligible_total={i} applied_total={i} saved_total_us={wait}")
                arrivals.append([i,t,t+wait,t+6])
            (folder/"game.log").write_text("\n".join(lines),encoding="utf-8")
            def save():
                with (folder/"frames.csv.game.csv").open("w",newline="",encoding="utf-8") as file:
                    writer = csv.writer(file)
                    writer.writerow(["game_frame","received_us","due_us","at_us"])
                    writer.writerows(arrivals)
            save()
            self.assertEqual(check.verify_pace(folder,dict(pace="native"))["events"],123)
            arrivals[-1][2]+=8
            save()
            with self.assertRaisesRegex(ValueError,"wrong baseline deadline"):
                check.verify_pace(folder,dict(pace="native"))

    def test_out_of_order_or_tampered_direct_coverage(self):
        rows,opts = stream()
        for wrong in (rows[:-1],rows[1:],rows+[rows[-1]], [rows[1],rows[0],*rows[2:]]):
            with self.assertRaises(ValueError):
                check.direct(wrong,opts)
        text = "\n".join(rows)
        for a,b in (("slot=1","slot=0"),("reference=1","reference=0"),("reference=0","reference=1"),
                    ("groups_y=4","groups_y=3"),("bands=0-1","bands=0-2"),("compact=1","compact=0"),
                    ("dispatches=5","dispatches=4"),("segments=4","segments=8"),
                    ("lo=11","lo=12"),("audit=1","audit=0"),("sparse=2","sparse=3")):
            with self.subTest(field=a):
                self.assertIn(a,text)
                with self.assertRaises(ValueError):
                    check.direct(text.replace(a,b,1).splitlines(),opts)

    def test_reference_full_grid_is_not_an_experimental_band(self):
        text = (check.ROOT/"build/p64/src/crates/render/src/trace.rs").read_text(encoding="utf-8")
        self.assertEqual(len(check.reference_pass(text)),64)
        for key in ("d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);",
                    "COMPUTE,bounce);","p62_copy(d, cmd, targets"):
            with self.subTest(key=key),self.assertRaises(ValueError):
                check.reference_pass(text.replace(key,"job.dense(d,cmd);"))

    def test_reference_images_and_reconstructed_hits(self):
        schedule = dict(references=1,traces=3)
        self.assertEqual(check.verify_images(sample(),schedule)["pairs"],7)
        for field in ("seam","changed","split_sha256"):
            result = sample()
            result["samples"][0]["images"]["motion"][field]=1
            with self.assertRaises(ValueError):
                check.verify_images(result,schedule)
        for k in ("openness","counters"):
            result=sample()
            result["samples"][0][k].pop()
            with self.assertRaises(ValueError):
                check.verify_images(result,schedule)
        result=sample()
        result["work"][0]["worker"]["evaluated"]+=1
        with self.assertRaises(ValueError):
            check.verify_images(result,schedule)

    def test_end_witness_and_duration_keep_strict_thresholds(self):
        result = dict(statistics=dict(full_run=dict(completed_traces=10000),
                                      first_180_seconds=dict(complete=True)),required_seconds=180,
                      scene=dict(end_confirmed=True),passed=True,reasons=[])
        schedule = dict(traces=10000,references=0)
        self.assertTrue(check.soak_result(result,schedule)["passed"])
        for section,key in (("scene","end_confirmed"),("statistics","complete")):
            d=copy.deepcopy(result)
            if section=="scene":
                d[section][key]=False
            else:
                d[section]["first_180_seconds"][key]=False
            self.assertFalse(check.soak_result(d,schedule)["passed"])
        self.assertFalse(check.soak_result(dict(result,passed=False,reasons=["one-second gap"]),schedule)["passed"])
        with self.assertRaises(ValueError):
            check.soak_result(result,dict(schedule,references=1))


if __name__=="__main__":
    unittest.main()
