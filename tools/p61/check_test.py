"""CPU-only paired-draw, audit and worker-pruning rejection tests."""
import importlib.util
from pathlib import Path
import sys
import unittest

previous = {k:sys.modules.get(k) for k in ("check","build","subcheck","stability_trace","run")}
paths = sys.path.copy()
spec = importlib.util.spec_from_file_location("_p61_cpu",Path(__file__).with_name("check.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def fixture(scene=True,raster=True,*,live=False):
    log = []
    def line(tag,**items):
        log.append(f"[{tag}] game_frame={game} "+" ".join(f"{k}={v}" for k,v in items.items()))
    for i in range(4):
        game = 4200 if not live else 4200+i//2
        draw = 1+i if live else 4701+i
        traced = not live or i in (0,2)
        audit = int(live and game==4201)
        n = i//2+1 if live else 4001+i
        line("p67-motion-copy",draw=draw,blocks=24,copy_us=3)
        line("p61-find",worker=1,ns=7,block=i,draw=0)
        if traced:
            if not live:
                line("p4-trace",trace_frame=n,draws=20,resources=123,slot=1,worker=1)
            line("p3-dispatch",worker=1,slot=1,trace_frame=n,audit=audit,full=0)
        line("p61-commands",worker=1,ns=9,block=i,draw=0)
        if raster:
            line("p61-raster",draw=draw,worker=1,slot=1,eligible=1,total=20,kept=16,omitted=4,
                 baseline=1,extra=3,clipped=6,no_write=1,cleared=3,copies=2,depth_copies=1,
                 clears=2,presents=1,area_before=3200,area_after=2600)
        line("p4-raster",omitted=4 if raster else 1,copies=2,reads_skipped=0,peeks_skipped=0)
        if traced:
            if not live:
                line("p4-trace",trace_frame=n,draws=20,resources=123,slot=0,worker=0)
            line("p3-bridge",trace_frame=n,primary_f=0,worker_f=1,resources=123)
            line("p3-dispatch",worker=0,slot=0,trace_frame=n,audit=audit,full=audit)
        if scene:
            line("p61-scene",draw=draw,commands=25,worker=int(traced),primary=int(traced),
                 builds=int(traced)*(1+audit),reused=int(traced),fallback=0,candidates=16*int(traced),
                 lights=5*int(traced),placements=11*int(traced),far=6*int(traced),
                 traced=int(traced),audit=audit,checked=audit*int(traced))
        if not live:
            line("p4-block",block=i,devices=2,draws=1)
    if live:
        log.append("[p2-mirror] complete draws=4 traces=2")
    return "\n".join(log)


class Verify(unittest.TestCase):
    def test_isolated_imports(self):
        self.assertEqual(paths,sys.path)
        for key,value in previous.items():
            self.assertIs(sys.modules.get(key),value)
        self.assertIs(c.verify_wire,c.p610.verify_wire)

    def test_all_four_frozen_modes_and_warmup(self):
        for scene in (False,True):
            for raster in (False,True):
                result=c.verify_prune(fixture(scene,raster),scene,raster)
                self.assertEqual((result["draws"],result["traces"]),(4,4))
                self.assertEqual(result["reused"],4*int(scene))
                self.assertEqual(result["area_saved"],2400*int(raster))
                self.assertEqual(result["extra"],12*int(raster))
                self.assertEqual(result["checked"],0)
        one="[p61-find] worker=0 ns=10\n[p4-trace] worker=0\n[p4-block] devices=1 draws=1"
        self.assertEqual(c.verify_prune(one,False,False)["draws"],0)
        with self.assertRaises(ValueError):
            c.verify_prune(one,True,False)

    def test_pair_identity_on_repeated_game_numbers(self):
        log=fixture(live=True)
        r=c.verify_prune(log,True,True,frames=[4201])
        self.assertEqual((r["draws"],r["traces"],r["reused"],r["builds"]),(4,2,2,3))
        self.assertEqual((r["audit"],r["checked"]),(2,1))
        for a,b in (("draw=2","draw=1"),("draws=4","draws=5"),("checked=1","checked=0"),
                    ("worker_f=1","worker_f=0"),("full=1","full=0"),("traced=1","traced=0"),
                    ("[p61-scene] game_frame=4200","[p61-scene] game_frame=4201")):
            with self.subTest(field=a),self.assertRaises(ValueError):
                c.verify_prune(log.replace(a,b,1),True,True,frames=[4201])

    def test_scene_fallback_and_memo_tables(self):
        row=dict(draw=100,game_frame=4000,commands=200,worker=1,primary=1,builds=2,
                 reused=0,fallback=1,candidates=170,lights=0,placements=0,far=0,
                 traced=1,audit=1,checked=0)
        self.assertEqual(c.scene_counts(row,100,4000,True,1)["fallback"],1)
        for key,val in dict(fallback=0,checked=1,builds=1,lights=2,placements=1,far=1,
                            candidates=201,worker=0,primary=0).items():
            with self.subTest(field=key),self.assertRaises(ValueError):
                c.scene_counts(dict(row,**{key:val}),100,4000,True,1)
        with self.assertRaises(ValueError):
            c.scene_counts(dict(row,reused=1,checked=1,fallback=0,placements=180),100,4000,True,1)

    def test_raster_ineligible_falls_back_to_baseline(self):
        row=dict(game_frame=300,draw=2,worker=1,slot=0,eligible=0,total=40,kept=38,
            omitted=2,baseline=2,extra=0,clipped=0,no_write=0,cleared=2,copies=3,depth_copies=0,
            clears=1,presents=1,area_before=0,area_after=0)
        legacy=dict(game_frame=300,copies=3,omitted=2)
        c.raster_counts(row,2,300,legacy,None)
        for k,v in dict(extra=1,clipped=1,area_before=400,baseline=1,slot=3).items():
            with self.subTest(field=k),self.assertRaises(ValueError):
                c.raster_counts(dict(row,**{k:v}),2,300,legacy,None)

    def test_no_clear_fast_path_keeps_nonempty_scissors_without_measuring_area(self):
        for total,omitted in ((0,0),(1,0),(20,0),(20,4),(20,20)):
            row=dict(game_frame=300,draw=2,worker=1,slot=0,eligible=1,total=total,kept=total-omitted,
                     omitted=omitted,baseline=0,extra=omitted,clipped=0,no_write=omitted,cleared=0,
                     copies=3,depth_copies=1,clears=0,presents=1,area_before=0,area_after=0)
            legacy=dict(game_frame=300,copies=3,omitted=omitted)
            out=c.raster_counts(row,2,300,legacy,dict(worker_f=0))
            self.assertEqual((out["kept"],out["no_write"]),(total-omitted,omitted))
        loop = (fixture().replace("baseline=1 extra=3 clipped=6 no_write=1 cleared=3",
                                  "baseline=0 extra=4 clipped=0 no_write=4 cleared=0")
                .replace("clears=2","clears=0").replace("area_before=3200 area_after=2600",
                                                      "area_before=0 area_after=0"))
        out=c.verify_prune(loop,True,True)
        self.assertEqual((out["eligible"],out["extra"],out["area_saved"]),(4,16,0))

    def test_no_clear_rejects_spatial_operations_and_false_no_write(self):
        row=dict(game_frame=300,draw=2,worker=1,slot=0,eligible=1,total=20,kept=16,omitted=4,
                 baseline=0,extra=4,clipped=0,no_write=4,cleared=0,copies=3,depth_copies=1,
                 clears=0,presents=1,area_before=0,area_after=0)
        legacy=dict(game_frame=300,copies=3,omitted=4)
        for drift in (dict(area_before=32),dict(area_before=32,area_after=32),
                      dict(area_before=32,area_after=31,clipped=1),dict(no_write=3,cleared=1),
                      dict(baseline=1,extra=3,no_write=3,cleared=1),dict(eligible=0),dict(clears=1)):
            with self.subTest(drift=drift),self.assertRaises(ValueError):
                c.raster_counts(dict(row,**drift),2,300,legacy,None)

    def test_reject_counter_drift_and_missing_records(self):
        text=fixture()
        for old,new in (("kept=16","kept=15"),("no_write=1","no_write=2"),("clipped=6","clipped=17"),
                        ("depth_copies=1","depth_copies=3"),("area_after=2600","area_after=4000"),
                        ("draws=20","draws=18"),("resources=123","resources=124"),
                        ("commands=25","commands=24"),("copies=2","copies=1"),
                        ("devices=2 draws=1","devices=2 draws=2")):
            with self.subTest(field=old),self.assertRaises(ValueError):
                c.verify_prune(text.replace(old,new,1),True,True)
        for tag in ("p67-motion-copy","p61-scene","p61-raster","p4-raster","p3-bridge","p3-dispatch"):
            lines=text.splitlines()
            i=next(i for i,s in enumerate(lines) if s.startswith(f"[{tag}]"))
            for bad in (lines[:i]+lines[i+1:], lines[:i]+[lines[i]]+lines[i:]):
                with self.subTest(tag=tag),self.assertRaises(ValueError):
                    c.verify_prune(bad,True,True)


if __name__=="__main__":
    unittest.main()
