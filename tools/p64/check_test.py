"""CPU-only P6.4 replay tests with synthetic retired GPU counters."""
import importlib.util
from pathlib import Path
import sys
import unittest

previous = {key:sys.modules.get(key) for key in ("build","run","check","audit","local_check","plan_check")}
paths = sys.path.copy()
spec = importlib.util.spec_from_file_location("_p64_cpu", Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def fixture(modern=True, flip=False, legacy=False, slow=False):
    """The first four equal feedback samples cause one change, then an audit and a cut."""
    opts = dict(adaptive=modern or legacy, legacy=legacy, early=True, direct=True, flip=flip,
                split=50, frames=[106], paths=4, bounces=4, transfer="both", rate=1)
    lines = []
    def line(tag, **row):
        lines.append(f"[{tag}] trace_frame={n} game_frame={100+n} " +
                     " ".join(f"{key}={value}" for key,value in row.items()))

    # Feedback cost: primary 100, worker max(110,90+15)+15, tail 20-15.
    # The DMA ends 20 us after the primary bounce. A 10 us worker guard
    # leaves the positive drive unchanged. Error 5 is clamped to 4 pp.
    for n in range(1, (3 if slow or legacy else 9)):
        audit = int(n == 6)
        cut = int(n == 8)
        sign = -1 if flip else 1
        pct = 50 + (2*sign if modern and 5 <= n <= 7 else 0)
        f = (0,0,1.6,2.56,3.136,2,2,3.6,0)[n]
        if legacy:
            f = 0 if n == 1 else 1.0
        if slow:
            f = 0
        source = 0 if n in (1,6,8) or slow else 5 if n == 7 else n-1
        if opts["adaptive"]:
            plan = dict(epoch=1+cut,reset=int(n==1 or cut),percent=pct,split_y=pct,
                        feedback=source,filtered=50+sign*f)
            line("p44-plan",**plan,width=1280,height=100,base=50,flip=int(flip),mode=2,
                 paths=4,bounces=4,rate=1,primary_us=100 if source else 0,
                 worker_us=125 if source else 0,tail_us=5 if source else 0)
            if modern:
                line("p64-plan", **plan,cut=cut,audit=audit,resources=777+n,
                     source_percent=(52 if not flip else 48) if n==7 else 50 if source else 0,
                     step=2*sign if n==5 else 0,gap_us=20 if source else 0,
                     guard_us=10 if source else 0,error_pp=sign*4 if source else 0)
        ml,mh,wl,wh = (pct,100,0,pct) if flip else (0,pct,pct,100)
        for role,(lo,hi) in ((1,(wl,wh)), (0,(ml,mh))):
            line("p62-work",worker=role,lo=lo,hi=hi,width=1280,rows=100,
                 direct_pixels=1280*(hi-lo), transferred=1280*(wh-wl),
                 bytes=24*1280*(wh-wl), audit=audit)
            if role:
                line("p4-local",worker=1,lo=wl,hi=wh,rows=100)
            else:
                line("p3-bridge",width=1280,height=100,split=pct,reverse=int(flip),resources=777+n)
            line("p3-dispatch",worker=role,split_y=pct,audit=audit,trace_width=1280,trace_height=100,
                 master_lo=ml,master_hi=mh,worker_lo=wl,worker_hi=wh)
        for role in (0,1):
            wrap = 1 << 36
            start = wrap-95 if not role else 320
            ticks = lambda seq: ",".join(str((start+t)%wrap) for t in seq)
            line("p3-timing",worker=role,bits=36,period_ns=1000,tick0=start,tick1=(start+100)%wrap,
                 tick2=(start+(100100 if slow else 110 if role else 120))%wrap)
            line("p63-early",worker=role,direct_ticks=ticks([5,10]))
            line("p41-dma",worker=role,bits=36,period_ns=1000,segments=1,
                 bounce_ticks=ticks([10,100]),copy_ticks=ticks([100,110] if role else [110,120]))
    return "\n".join(lines),opts


class Check(unittest.TestCase):
    def test_namespace(self):
        self.assertEqual(paths, sys.path)
        for key, value in previous.items():
            self.assertIs(sys.modules.get(key), value)

    def test_paired_retirement_audit_reset_flip_and_wrap(self):
        for flip in (False, True):
            report = check.verify_schedule(*fixture(flip=flip))
            self.assertEqual(report["feedback_age"], {1:4,2:1})
            self.assertEqual(report["steps"], {-2 if flip else 2:1})
            self.assertEqual(report["resets"], 2)
            self.assertEqual(report["last"], 50)
            self.assertEqual(report["no_feedback"], {"audit":1, "reset":2})

    def test_abnormal_samples_not_consumed(self):
        text, opts = fixture(slow=True)
        report = check.verify_schedule(text,opts)
        self.assertEqual((report["feedback"],report["rejected_samples"]),(0,1))
        with self.assertRaises(ValueError):
            check.verify_schedule(text.replace("feedback=0","feedback=1"),opts)

    def test_reversal_requires_dwell_and_reduces_magnitude(self):
        filtered,pct,streak,direction = 52.,52,0,1
        for age in range(1,13):
            filtered,pct,streak,direction = check.step(50,filtered,pct,-4,streak,direction,age)
            self.assertEqual(pct,52 if age<12 else 51)
        self.assertEqual((filtered,streak,direction),(51.,0,-1))
        self.assertEqual(check.step(50,51.,51,0.2,2,-1,20)[2],0)

    def test_lost_or_late_clock(self):
        text, opts = fixture()
        lines = text.splitlines()
        final = next(x for x in lines if x.startswith("[p41-dma]") and "worker=1" in x)
        lines.remove(final)
        for broken in (lines,lines+[final],lines+[final,final]):
            with self.assertRaises(ValueError):
                check.verify_schedule("\n".join(broken),opts)

    def test_stale_feedback_cut_step_or_dispatch_tampering(self):
        text, opts = fixture()
        for before, after in (("feedback=5","feedback=6"), ("source_percent=52","source_percent=50"),
                              ("cut=1","cut=0"), ("resources=780","resources=777"),
                              ("audit=1","audit=0"), ("epoch=2","epoch=1"), ("step=2","step=1"),
                              ("gap_us=20","gap_us=-20"), ("error_pp=4","error_pp=-4"),
                              ("guard_us=10","guard_us=11"), ("worker_us=125","worker_us=124"),
                              ("filtered=51.6","filtered=51.5"), ("master_hi=52","master_hi=51"),
                              ("direct_pixels=66560","direct_pixels=66559")):
            with self.subTest(field=before):
                self.assertIn(before, text)
                with self.assertRaises(ValueError):
                    check.verify_schedule(text.replace(before,after,1),opts)

    def test_legacy_and_fixed_controls(self):
        for old in (True,False):
            text,opts = fixture(modern=False,legacy=old)
            report = check.verify_schedule(text,opts)
            self.assertEqual(report["mode"],"legacy" if old else "fixed")
            self.assertEqual(report["feedback"],int(old))
            with self.assertRaises(ValueError):
                check.verify_schedule(text,dict(opts,legacy=False,adaptive=True))
            with self.assertRaises(ValueError):
                check.verify_schedule(text.replace("split=50","split=51",1),opts)

    def test_launch_contract(self):
        for wanted in ("p64","legacy","fixed"):
            choices = dict(legacy=wanted=="legacy",adaptive=wanted!="fixed")
            env = dict(SB4_ADAPTIVE="1") if choices["adaptive"] else {}
            if wanted == "p64":
                env["SB4_P64"]="1"
            args = dict(options=choices,env=env)
            self.assertEqual(check.launch_mode(args,dict(scheduler=wanted)),wanted)
            with self.assertRaises(ValueError):
                check.launch_mode(args,dict(scheduler="single"))
            env["SB4_P64"]="0" if wanted=="p64" else "1"
            with self.assertRaises(ValueError):
                check.launch_mode(args,dict(scheduler=wanted))
        with self.assertRaises(ValueError):
            check.mode(dict(legacy=True,adaptive=False))


if __name__=="__main__":
    unittest.main()
