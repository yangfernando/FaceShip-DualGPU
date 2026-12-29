"""Synthetic P4 tests. All process launches and communication preflights are mocked."""
import csv
import argparse
import re
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec=importlib.util.spec_from_file_location("_p4_perf_test",Path(__file__).with_name("perf.py"))
perf=importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf)
run=perf.launch


def small(*extra):
    return run.parse(["case","--route","title","--frame","600","--warmup","2",
                      "--draws","3","--width","1280","--rate","2",*extra])


def logs(a):
    lines=["[p2-device] worker=false pci=01:00.0 uuid=d0f51a41a2a7e01d0adb68bdf0545829 luid=00000000000161a5 family=0 mirror=false",
           "[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution 1280x720, 1x MSAA, presenting Some(MAILBOX)"]
    ordinal=0
    labels="game_frame=600 warmup=2 blocks=3 draws=3"
    offscreen=f"offscreen=1 swapchain_present=0 devices={1+int(a.require_dual)}"
    lines.append(f"[p4-begin] {labels} first_row=1 {offscreen} output_width=1280 output_height=720 resources=75909")
    for block,n in enumerate([2,3,3,3]):
        first=ordinal+1
        for i in range(n):
            ordinal+=1
            for worker in ((1,0) if a.require_dual else (0,)):
                serial=ordinal+40
                phase=perf.phase(2,a.seed+i)
                audit=int(a.audit and block==1 and i==0 and worker==0)
                role=f"worker={worker} pci=0{1+2*worker}:00.0 slot={ordinal%2}"
                tag=f"seq={ordinal} block={block} draw={i} trace_frame={serial} {role}"
                lines.append(f"[p4-trace] {tag} game_frame=600 width=1280 rows=720 rate=2 phase={phase} "
                             f"paths=1 bounces=4 records=13 corners=39 draws=21 resources=75909 "
                             f"signature=ab01123456789012 geometry=ab12456789012345 seed={a.seed+i} "
                             f"audit={audit} history_reset={int(i==0)}")
                lines.append(f"[p4-gpu] {tag} bits=32 period_ns=1 tick0=4294966296 tick1=0 "
                             "tick2=2000 tick3=2700 pre_us=1 bounce_us=2 post_us=0.7")
                if audit:
                    lines.append("[p4-audit] seq=3 block=1 draw=0 width=640 height=360 pixels=230400 hits=11 "
                                 "nonzero=10 around=1234567890abcdef specular=0123456789abcdef")
        lines.append(f"[p4-block] block={block} game_frame=600 draws={n} first_row={first} {offscreen} "
                     f"wall_ns={n*100000} pump_ns=20 elapsed_ns={n*100000-20} outputs={n}")
    lines.append(f"[p4-complete] {labels}")
    return "\n".join(lines)


def source(audit=False):
    return dict(id="fixture",mode="full",audit=audit,configuration=dict(seed=1),input={},
                scene=dict(geometry="abc",signature="def",resources=12,raster_draws=10),
                exe_sha256="b",split=0,readback=dict(around="123",specular="456"),
                trials=[dict(wall_fps=x) for x in (100,110,120)])


def suite_log(a):
    profile=vars(a).copy()
    lines=["[p4-suite] game_frame=600 stages=3"]
    for mode in [2,1,0]:
        profile.update(require_dual=mode==2, single=mode!=2)
        first=(2-mode)*11
        lines.append(f"[p4-stage] game_frame=600 mode={mode} first_row={first+1}")
        for line in logs(argparse.Namespace(**profile)).splitlines():
            if not line.startswith("[p4-"):
                continue
            line=re.sub(r"first_row=(\d+)",lambda m:f"first_row={int(m[1])+first}",line)
            line=re.sub(r"trace_frame=(\d+)",lambda m:f"trace_frame={int(m[1])+first-40}",line)
            lines.append(line)
            if not line.startswith("[p4-trace] ") or mode==0:
                continue
            q=perf.fields(line)
            n=q["trace_frame"]
            common=f"trace_frame={n} game_frame=600"
            budget=f"rate=2 paths=1 bounces=4 phase={q['phase']}"
            slot=q["slot"]
            if mode==1:
                lines.append(f"[p2-split] {common} slot={slot} worker=0 pci=01:00.0 width=640 height=360 "
                             f"rate=2 phase={q['phase']} paths=1 split=180 audit=0 top_us=1.0 bottom_us=1.0 "
                             "bits=32 period_ns=1 tick0=200 tick1=1200 tick2=2200")
                continue
            role=q["worker"]
            if role:
                for i in range(4):
                    lines.append(f"[p3-segment] {common} slot={slot} index={i} lo={180+45*i} hi={225+45*i}")
            else:
                lines.append(f"[p3-bridge] {common} {budget} slot={(n-1)%3} worker_f={slot} primary_f={slot} "
                             "width=640 height=360 split=180 reverse=0 segments=4 bytes=1843200 "
                             "ready_wait_us=1.0 consume_wait_us=0.0 merge_submit_us=2.0 host_wait_us=1.0 resources=75909")
            lines.append(f"[p3-dispatch] {common} {budget} worker={role} pci={q['pci']} slot={slot} audit=0 "
                         f"trace_width=640 trace_height=360 split_y=180 master_lo=0 master_hi=180 "
                         f"worker_lo=180 worker_hi=360 dispatches={1+role*3} full=0 flip=0")
            if not role:
                for worker in (0,1):
                    lines.append(f"[p3-timing] {common} worker={worker} pci=0{1+worker*2}:00.0 slot={slot} "
                                 "audit=0 local_us=1.0 tail_us=1.0 bits=32 period_ns=1 tick0=0 tick1=1000 tick2=2000")
        lines.append(f"[p4-stage-end] game_frame=600 mode={mode} first_row={1+first} draws=11")
    return "\n".join(lines+["[p4-suite-complete] game_frame=600 stages=3",
                            "[p2-mirror] complete draws=12 traces=11"])


def frame_log(path,count):
    keys="game_frame shown t upscale_us present_us gpu_us cpu_us wait_us start_us end_us draws uploads upload_bytes".split()
    with path.open("w",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(keys)
        writer.writerow([600,1,"","",1,6,2,1,0,1,17,0,0])
        for i in range(count):
            writer.writerow([600,0,"","",0,6,2,1,i*90+2,i*90+75,17,0,0])


class Bench(unittest.TestCase):
    def test_suite_stages_and_isolation(self):
        a=small("--suite")
        self.assertTrue(a.require_dual)
        self.assertEqual(run.recipe(a,Path.cwd())[2]["SB4_P4_SUITE"],"1")
        text=suite_log(a)
        with tempfile.TemporaryDirectory() as tmp:
            out=Path(tmp)
            frame_log(out/"frames.csv",33)
            (out/"report.json").write_text("{}")
            def parse_suite(body,settings=a):
                return perf.inspect_suite(out,settings,body,dict(exe_sha256="b",input={}),dict(process_seconds=3))
            summary=parse_suite(text)
            self.assertEqual([r["trace_start"] for r in summary["runs"]],[1,12,23])
            self.assertEqual(summary["comparison"]["case:dual"]["vs_same_split"]["median"],1)
            audit=small("--suite","--audit")
            self.assertEqual(parse_suite(suite_log(audit),audit)["comparison"],{"identical_readback":True})
            split="[p4-stage] game_frame=600 mode=1 first_row=12"
            for left,right in [(split,split+"\n[p3-timing] stray=1"),(split,split[:-2]+"13"),
                               ("trace_frame=12","trace_frame=11"),("trace_frame=23","trace_frame=24"),
                               ("[p4-stage-end]","[missing]"),("devices=2","devices=1"),
                               ("outputs=3","outputs=2"),("reverse=0","reverse=1")]:
                with self.subTest(left=left), self.assertRaises(ValueError):
                    parse_suite(text.replace(left,right,1))

    def test_import_isolation_and_defaults(self):
        self.assertIn("p3",str(run.p3.__file__))
        self.assertIn("baseline",str(run.baseline.__file__))
        self.assertIn("p4",str(run.build.EXE))
        a=run.parse(["test","--require-dual","--flip","--split","55"])
        config,cmd,env,stage=run.recipe(a,Path.cwd())
        self.assertEqual((a.draws,a.warmup,a.timeout),(1000,300,360))
        self.assertNotIn("--timeout",cmd)
        self.assertIn("--frame-log",cmd)
        self.assertNotIn("--dump-frames",cmd)
        self.assertIn("frame_interpolation = false",config)
        self.assertIn('internal_resolution = "2160p"',config)
        self.assertEqual(env["SB4_P3_FLIP"],"1")
        self.assertEqual(env["SB4_P2_SPLIT"],"55")
        self.assertEqual(stage,"IslandFleetGalaxy:1@f2620")
        for invalid in (["--flip"],["--require-dual","--split","0"],["--warmup","0"],
                        ["--timeout","0"],["--seed","4294967295"]):
            with self.assertRaises(ValueError):
                small(*invalid)

    def test_fixed_seed_and_time(self):
        a=small("--require-dual")
        scene,blocks,traces,gpu,audits=perf.parse_fixed(logs(a),a)
        self.assertEqual([x["draws"] for x in blocks],[2,3,3,3])
        self.assertEqual([traces[i,0]["seed"] for i in (3,6,9)],[1,1,1])
        self.assertEqual(len(gpu),22)
        self.assertFalse(audits)
        self.assertEqual(scene["records"],13)

    def test_faults(self):
        a=small("--require-dual")
        log=logs(a)
        for left,right in [("geometry=ab","geometry=ac"),("signature=ab","signature=ac"),
                           ("history_reset=1","history_reset=0"),("resources=75909","resources=75908"),
                           ("swapchain_present=0","swapchain_present=1"),("seq=3","seq=4"),
                           ("tick3=2700","tick3=2701"),("phase=3","phase=1"),
                           ("seed=1","seed=3"),("elapsed_ns=199980","elapsed_ns=199981"),
                           ("first_row=3","first_row=4"),("slot=1","slot=4"),
                           ("[p4-trace]","[missing]"),("[p4-block]","[missing]"),
                           ("[p4-complete]","[missing]"),("[p4-gpu]","[missing]")]:
            with self.subTest(left=left),self.assertRaises(ValueError):
                perf.parse_fixed(log.replace(left,right,1),a)

    def test_audit_cannot_enter_timings(self):
        a=small("--audit")
        self.assertEqual(len(perf.parse_fixed(logs(a),a)[-1]),1)
        with self.assertRaises(ValueError):
            perf.parse_fixed(logs(a),small())
        ref=source(True)
        for invalid in (dict(audit=False),dict(readback={"around":"000"})):
            with self.assertRaises(ValueError):
                perf.compare([ref,dict(ref,mode="dual",id="D",**invalid)],True)

    def test_multi_split(self):
        ref=source()
        single=dict(ref,id="S",mode="split",split=50)
        dual=dict(ref,id="D",mode="dual",split=50,trials=[dict(wall_fps=x) for x in (120,110,160)])
        other=dict(dual,id="D2",split=66)
        comparison=perf.compare([ref,single,dual,other],False)
        self.assertEqual(comparison["D"]["vs_same_split"]["median"],1.2)
        self.assertNotIn("vs_same_split",comparison["D2"])
        for key in ("resources","geometry","signature","raster_draws"):
            with self.assertRaises(ValueError):
                perf.compare([ref,dict(dual,scene=dict(ref["scene"],**{key:"other"}))],False)

    def test_external_timeout_and_strict_preflight(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(run,"RUNS",Path(tmp)), \
                patch.object(run,"manifest",return_value={"exe":"a"}), \
                patch.object(run.baseline,"check_disc",return_value={"game_id":"SB4E01","dol_sha256":run.check3.DOL}), \
                patch.object(run.subprocess,"run",side_effect=subprocess.TimeoutExpired("synthetic",10)) as sub, \
                patch.object(run.p3,"preflight",side_effect=ValueError("probe unavailable")):
            with self.assertRaisesRegex(ValueError,"probe unavailable"):
                run.launch(small("--require-dual"))
            sub.assert_not_called()
            with self.assertRaises(FileExistsError):
                run.launch(small())
            a=small("--timeout","10")
            a.id="timeout"
            with self.assertRaises(subprocess.TimeoutExpired):
                run.launch(a)
            self.assertEqual(sub.call_args.kwargs["timeout"],10)
            self.assertNotIn("--timeout",sub.call_args.args[0])
            report=run.check3.read(Path(tmp)/"timeout/report.json")
            self.assertTrue(report["timeout"])
            self.assertFalse(report["passed"])

    def test_isolated_mock_launch_and_recheck(self):
        a=small()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            exe=root/"sb4-game.exe"
            exe.write_bytes(b"synthetic binary placeholder")
            manifest={"exe":run.build.digest(exe),"commit":run.build.COMMIT,"stable_emitters":True}
            run.baseline.save(root/"manifest.json",manifest)
            input_data=dict(game_id="SB4E01",dol_sha256=run.check3.DOL,entry="0x80004050")
            def simulated(cmd,*,stdout,cwd,**options):
                stdout.write(logs(a).encode())
                frame_log(cwd/"frames.csv",11)
                return subprocess.CompletedProcess(cmd,0)
            with patch.object(run,"RUNS",root),patch.multiple(run.build,EXE=exe,BUILD=root), \
                    patch.object(run.baseline,"check_disc",return_value=input_data), \
                    patch.object(run.subprocess,"run",side_effect=simulated), \
                    patch.object(run.time,"monotonic",side_effect=[0,5]):
                run.launch(a)
                summary=perf.inspect(a.id,manifest)
                self.assertEqual(summary["median_wall_fps"],10000)
                self.assertEqual(summary["warmup"]["draws"],2)
                self.assertEqual(summary["scene"]["raster_draws"],17)
                self.assertEqual(len(summary["trials"]),3)
                (root/"case/game.log").write_text("truncated")
                with self.assertRaisesRegex(ValueError,"modified evidence"):
                    perf.inspect(a.id,manifest)


if __name__=="__main__":
    unittest.main()
