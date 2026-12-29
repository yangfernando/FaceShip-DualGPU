"""Synthetic P6.3 clock, byte accounting and identity checks. No device execution."""
import importlib.util
from pathlib import Path
import sys
import unittest


_prior = {k:sys.modules.get(k) for k in ("build","audit","check","plan_check","local_check","run")}
_paths = sys.path.copy()
spec = importlib.util.spec_from_file_location("_p63_validation",Path(__file__).with_name("check.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def fixture(role=1, flip=False, origin=1000):
    bits = 36
    wrap = 1 << bits
    ticks = lambda offsets: ",".join(str((origin+x)%wrap) for x in offsets)
    if role:
        work = [10,30,30,50,50,70,70,90]
        # 30 us overlaps the bounce work; the last 10 us begins at its end.
        copies = [40,50,50,60,70,80,90,100]
    else:
        work = [10,90]
        copies = [40,50,50,60,70,80,90,100]
    queue = dict(graphics=0,transfer=1,graphics_bits=64,transfer_bits=bits,
                 pci=check.audit.DEVICES[role][0])
    key = dict(trace_frame=1,game_frame=600,worker=role,pci=queue["pci"],slot=role)
    dma = dict(**key,family=1,mode=2,bits=bits,period_ns=1000,bytes=1536,segments=4,
               bounce_ticks=ticks(work),copy_ticks=ticks(copies),
               bounce_us="80.000000",copy_us="40.000000",overlap_us="30.000000")
    early = dict(**key,family=1,lo=0 if flip else 4,hi=4 if flip else 8,
                 segments=4,direct_bytes=512,bounce_bytes=1024,bytes=1536,direct_ticks=ticks([5,40]),
                 direct_us="35.000000",direct_overlap_us="30.000000",
                 total_copy_us="75.000000",total_overlap_us="60.000000")
    timing = dict(**key,bits=64,period_ns=1000,tick0=origin,tick1=origin+90,tick2=origin+110)
    bridge = dict(trace_frame=1,game_frame=600,width=16,height=8,split=4,reverse=int(flip),
                  worker_f=1,primary_f=0,segments=4,bytes=1536)
    return dma,early,timing,bridge,queue,role,2


class Check(unittest.TestCase):
    def test_isolated_imports(self):
        for key,obj in _prior.items():
            self.assertIs(sys.modules.get(key),obj)
        self.assertEqual(_paths,sys.path)

    def test_full_transfer_with_clock_wrap_and_ownership_flip(self):
        for role in (0,1):
            for flip in (False,True):
                result = check.sample(*fixture(role,flip,(1<<36)-20))
                self.assertEqual(result["total_copy_us"],75)
                self.assertEqual(result["total_overlap_us"],60)
                self.assertTrue(result["direct_started_before_bounce"])

    def test_legacy_control_has_no_extra_copy(self):
        dma,_,*rest = fixture()
        result = check.sample(dma,None,*rest)
        self.assertEqual((result["direct_us"],result["total_copy_us"],result["total_overlap_us"]),(0,40,30))

    def test_early_metadata_and_totals(self):
        for key,value in dict(lo=0,hi=7,segments=3,worker=0,family=0,pci="01:00.0",trace_frame=2,
                              game_frame=601,slot=0,bytes=1024,direct_bytes=1024,bounce_bytes=512,
                              direct_us=34,direct_overlap_us=29,total_copy_us=76,total_overlap_us=59).items():
            args = fixture()
            args[1][key] = value
            with self.subTest(key=key),self.assertRaises(ValueError):
                check.sample(*args)

    def test_precedence_and_query_coverage(self):
        for idx,key,value in [(1,"direct_ticks","1005,1041"),(1,"direct_ticks","1040,1005"),
                              (1,"direct_ticks","1000,1000"),(1,"direct_ticks","1005,1040,1040,1041"),
                              (0,"copy_ticks","1040,1050"),(0,"period_ns",0),(0,"bits",32),
                              (0,"overlap_us","nan"),(0,"bounce_us","79.9"),(2,"tick2",1099)]:
            args = fixture()
            args[idx][key] = value
            with self.subTest(key=key,value=value),self.assertRaises(ValueError):
                check.sample(*args)

    def test_copy_cannot_start_before_source_band_finishes(self):
        args = fixture()
        args[0]["copy_ticks"]="1020,1030,1050,1060,1070,1080,1090,1100"
        with self.assertRaisesRegex(ValueError,"unfinished"):
            check.sample(*args)

    def test_missing_or_duplicate_packets(self):
        def line(tag,row):
            return f"[{tag}] " + " ".join(f"{k}={v}" for k,v in row.items())
        records = []
        for role in (0,1):
            dma,early,timing,bridge,queue,_,_ = fixture(role)
            if not role:
                records.append(line("p3-bridge",bridge))
            queue.update(worker=role,granularity="1,1,1",flags=12,calibrated=1,requested=2,queue_index=0)
            records.extend([line("p41-queue",queue), line("p3-timing",timing),
                            line("p41-dma",dma),line("p63-early",early)])
        opts = dict(transfer="both",direct=True,rate=1,early=True,local_worker=True,reverse=False)
        summary = dict(traces=1,bytes=1536)
        result = check.verify_dma("\n".join(records),opts,summary)
        self.assertEqual(result["direct_bytes"],512)
        self.assertEqual(result["worker"]["overlap_fraction"],0.8)
        for bad in (records[:-1], records + records[-1:]):
            with self.assertRaises(ValueError):
                check.verify_dma("\n".join(bad),opts,summary)
        with self.assertRaises(ValueError):
            check.verify_dma("\n".join(records),dict(opts,early=False),summary)


if __name__=="__main__":
    unittest.main()
