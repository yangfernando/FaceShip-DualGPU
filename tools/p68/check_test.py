"""Offline schedule, clock and binding tests. No game, compiler or GPU calls."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

saved = {k:sys.modules.get(k) for k in ("build","run","check","stability_trace","balance","bands")}
paths = sys.path.copy()
spec = importlib.util.spec_from_file_location("_p68_offline_test",Path(__file__).with_name("check.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def line(tag, **row):
    return f"[{tag}] "+" ".join(f"{key}={value}" for key,value in row.items())


def direct_log(balance, bands):
    opts = dict(balance=balance,bands=bands,frames=[101],width=1280,flip=False,
                segments=16,adaptive=True,compact=True)
    lines = []
    for n in range(1,15):
        g = 100+n
        feedback = n-1 if n>=3 else 0
        counts = (32,8) if bands and n>=13 else (16,16)
        tag = dict(trace_frame=n,game_frame=g)
        header = dict(**tag,percent=50,step=0,feedback=feedback)
        lines.append(line("p64-plan",**header,audit=int(n==1),reset=int(n==1)))
        if balance:
            lines.append(line("p68-balance",**header))
        if bands:
            lines.append(line("p68-plan",**tag,primary=counts[0],worker=counts[1],
                              reset=int(n==1),feedback=feedback,used=int(bool(feedback)),
                              primary_us=4000 if feedback else 0,worker_us=600 if feedback else 0))
        for role in (1,0):
            job = c.geometry(1280,720,360,720,counts[role],True,role)
            lines.append(line("p67-direct",**tag,worker=role,slot=role,audit=int(n==1),
                              reference=int(not role and n==1),**job))
            if not role:
                lines.append(line("p3-bridge",**tag,width=1280,height=720,split=360,worker_f=1,
                                  primary_f=0,reverse=0,rate=1,bytes=1280*360*24))
            lines.append(line("p3-dispatch",**tag,worker=role))
        if bands:
            for role,duration in enumerate((4000,600)):
                device = dict(**tag,worker=role,slot=role,bits=36,period_ns=1000)
                lines.append(line("p68-direct",**device,tick0=100,tick1=100+duration,direct_us=duration))
                lines.append(line("p3-timing",**device,tick0=150+duration))
    return lines,opts


def fast_log():
    rows = []
    for n in (1,2):
        t=n-1
        header = dict(trace_frame=n,game_frame=100+n,feedback=t,percent=50,
                      step=0,filtered=50 if n==1 else 52.2)
        rows.append(line("p64-plan",**header,reset=int(n==1),source_percent=50*t,
                         gap_us=20*t,guard_us=10*t,error_pp=4*t))
        rows.append(line("p68-balance",**header,flip=0,p_tick=10*t,w_tick=20*t,p_bits=36*t,
                         w_bits=36*t,p_ns=1*t,w_ns=1*t,p_us=100*t,w_us=100*t,
                         p_span_us=110*t,w_span_us=110*t,copy_us=15*t,p_outer_us=0,
                         w_outer_us=0,credit_us=0,drive_pp=4*t,streak=t,direction=0))
        for role in (0,1):
            rows.append(line("p3-timing",trace_frame=n,worker=role,local_us=100,tail_us=10))
            rows.append(line("p41-dma",trace_frame=n,worker=role,bounce_ticks=f"{10+10*role},100",
                             bits=36,period_ns=1))
            rows.append(line("p63-early",trace_frame=n,worker=role,total_copy_us=15))
    return "\n".join(rows)


class Replay(unittest.TestCase):
    def test_isolated_paths(self):
        self.assertEqual(paths,sys.path)
        for k,m in saved.items():
            self.assertIs(sys.modules.get(k),m)
        self.assertEqual(c.stability.p64.build.EXE,c.ROOT/"build/p68/target/release/sb4-game.exe")
        self.assertEqual(c.p67.build.EXE,c.build.EXE)

    def test_full_coverage(self):
        for segments in (1,2,4,8,16,32,64):
            for role in (0,1):
                for lo,hi in ((0,1),(1023,2160),(0,1283)):
                    job = c.geometry(3840,2160,lo,hi,segments,True,role)
                    y = ((hi-lo if role else 2160)+7)//8
                    parts = [tuple(map(int,item.split("-"))) for item in job["bands"].split(",")]
                    self.assertEqual(len(parts),min(segments,y))
                    self.assertEqual([i for a,b in parts for i in range(a,b)],list(range(y)))
        with self.assertRaises(ValueError):
            c.geometry(3840,2160,0,500,24,False,0)

    def test_four_policy_combinations(self):
        for fast in (False,True):
            for dynamic in (False,True):
                logs,opts = direct_log(fast,dynamic)
                result=c.direct(logs,opts)
                self.assertEqual(result["references"],1)
                self.assertEqual(result["band_histogram"],{"16/16":12,"32/8":2} if dynamic else {"16/16":14})
                self.assertEqual(result["band_changes"],int(dynamic))
                self.assertEqual(result["band_feedback"],12*int(dynamic))
                with self.assertRaises(ValueError):
                    c.direct(logs,dict(opts,balance=not fast))
                with self.assertRaises(ValueError):
                    c.direct(logs,dict(opts,bands=not dynamic))

    def test_fixed_split_and_requested_controls(self):
        opts = dict(opaque=True,secondary=1,segments=64,compact=True,soak=False,
                    pace="native",dual=True,upscale="off",fg=0,images=False,legacy=False,
                    interpolate=False,frames=[101],local_worker=True,early=True,adaptive=False,
                    route="sky",transfer="both",rate=1,direct=True,balance=False,bands=False)
        env = dict(SB4_P67="1",SB4_P67_LOG="1",SB4_P67_PACE="native",SB4_P67_SECONDARY="1",
                   SB4_P67_OPAQUE="1",SB4_P67_SEGMENTS="64",SB4_P67_COMPACT="1",
                   SB4_P68_BALANCE="0",SB4_P68_BANDS="0")
        plan = dict(env=env,options=opts,exe_sha256="hash",build=dict(exe="hash"))
        report = dict(pace="native",requested=opts,policy=dict(balance=False,bands=False),
                      lighting=dict(opaque=True,secondary=1,segments=64,compact=True))
        self.assertEqual(c.settings(plan, report),opts)
        for flag in ("SB4_P68_BALANCE","SB4_P68_BANDS"):
            with self.assertRaises(ValueError):
                c.settings(dict(plan,env=dict(env,**{flag:"1"})),report)
        with self.assertRaises(ValueError):
            c.settings(plan,dict(report,policy=dict(balance=False,bands=True)))
        logs, a = direct_log(False,False)
        result = c.direct([x for x in logs if not x.startswith("[p64-plan]")],dict(a,adaptive=False))
        self.assertEqual(result["band_histogram"],{"16/16":14})

    def test_no_stale_audited_partial_or_timed_out_inputs(self):
        b = c.Bands(8)
        def replay(n,t,used):
            p = dict(trace_frame=n,game_frame=n,reset=int(n==1),feedback=t,audit=int(n==3))
            d = dict(p,primary=8,worker=8,used=int(used),
                     primary_us=1500 if used else 0,worker_us=1000 if used else 0)
            b.advance(p,d)
        replay(1,0,False)
        b.times[1,0]=1500
        replay(2,1,False)
        b.times[1,1]=1000
        replay(3,1,False)
        replay(4,1,True)
        replay(5,1,False)
        b.times[2,0],b.times[2,1]=1500,100000
        replay(6,2,False)
        b.times[2,1]=1000
        replay(16,2,False)
        self.assertEqual(b.samples,1)

    def test_forged_decisions_or_timestamps(self):
        rows,opts = direct_log(True,True)
        text = "\n".join(rows)
        for before,after in (("primary=32 worker=8","primary=16 worker=8"),
                             ("feedback=12 used=1","feedback=9 used=1"), ("worker_us=600","worker_us=601"),
                             ("direct_us=600","direct_us=0"), ("tick1=4100","tick1=4099"),
                             ("groups_y=90","groups_y=80"), ("reference=1","reference=0")):
            with self.subTest(field=before):
                self.assertIn(before,text)
                with self.assertRaises(ValueError):
                    c.direct(text.replace(before,after,1).splitlines(),opts)
        for broken in (rows[:-1], rows+[rows[-1]]):
            with self.assertRaises(ValueError):
                c.direct(broken,opts)

    def test_wrap_and_queue_order(self):
        row=dict(trace_frame=1,game_frame=5,worker=1,slot=0,bits=36,period_ns=1)
        direct=dict(row,tick0=(1<<36)-400,tick1=100,direct_us=.5)
        self.assertEqual(c.direct_time(direct,dict(row,tick0=125)),.5)
        for bad in (dict(row,tick0=99),dict(row,tick0=105,slot=1),dict(row,tick0=125,period_ns=2)):
            with self.assertRaises(ValueError):
                c.direct_time(direct,bad)

    def test_dwell_reversal_cut_and_audit(self):
        b = c.Bands(16)
        for n in range(1,39):
            t = max(0,n-3)
            reset = n in (1,38)
            policy = dict(trace_frame=n,game_frame=n,feedback=t,audit=int(n==9),reset=int(reset))
            pair = (4500.,600.) if n<14 else (500.,5000.)
            b.times[t,0],b.times[t,1] = pair
            used = n>=4 and n not in (9,14,15,38)
            p,w = (32,8) if 13<=n<37 else (16,16)
            decision = dict(trace_frame=n,game_frame=n,feedback=t,used=int(used),
                            primary_us=pair[0] if used else 0,worker_us=pair[1] if used else 0,
                            primary=p,worker=w,reset=int(reset))
            self.assertEqual(b.advance(policy,decision),(p,w))
        self.assertEqual(b.changes,2)

    def test_primary_thresholds_by_band_count(self):
        # An exact boundary is neutral. Hold worker load fixed in its own
        # neutral interval while checking each primary transition.
        for seed,us,expected in ((8,1400,8),(8,1401,16),(16,1440,16),(16,1441,32),
                                 (16,960,16),(16,959,8),(32,1120,32),(32,1119,16),
                                 (32,2880,32),(32,2881,64),(64,2240,64),(64,2239,32)):
            with self.subTest(seed=seed,us=us):
                b=c.Bands(seed)
                for n in range(1,14):
                    f=max(n-3,0)
                    b.times[f,0],b.times[f,1]=us,seed*150
                    p = dict(trace_frame=n,game_frame=n,feedback=f,reset=int(n==1),audit=0)
                    d = dict(p,primary=expected if n==13 else seed,worker=seed,used=int(f>0),
                             primary_us=us if f else 0,worker_us=seed*150 if f else 0)
                    b.advance(p,d)

    def test_fast_raw_sources_and_restoration(self):
        original = c.p64.step
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"game.log"
            def replay(text):
                path.write_text(text,encoding="utf-8")
                with c.controller(path,dict(balance=True,flip=False)) as engine:
                    self.assertEqual(c.p64.step(50,50.,50,4.,0,0,1),(52.2,50,1,0))
                return engine
            engine = replay(fast_log())
            self.assertEqual((engine.idle,engine.feedback),(1,1))
            for x,y in (("credit_us=0","credit_us=3"),("p_tick=10","p_tick=11"),
                        ("copy_us=15","copy_us=20"),("streak=0","streak=1"),("flip=0","flip=1")):
                with self.subTest(field=x),self.assertRaises(ValueError):
                    replay(fast_log().replace(x,y,1))
                self.assertIs(c.p64.step,original)


if __name__=="__main__":
    unittest.main()
