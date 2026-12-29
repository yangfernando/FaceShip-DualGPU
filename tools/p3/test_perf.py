"""CPU-only synthetic tests for perf.py. Never launches FaceShip or Vulkan."""
import csv
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import perf
from test_dispatch_check import fixture as dispatch_fixture


def frame(i):
    return dict(game_frame=i+1, shown=1, blended=int(i>0), t="", draws=10,
                gpu_us=12_000+i, start_us=20000*i,end_us=20000*(i+1),
                wait_us=3000, cpu_us=9000, present_us=300, image_wait_us=50)


def timer(i):
    return (f"[p2-split] trace_frame={i} slot={i%2} worker=0 pci=01:00.0 width=1280 height=720 "
            f"rate=1 phase=0 split=360 audit=0 top_us=3000.000000 bottom_us=4000.000000 "
            f"bits=64 period_ns=1 tick0=100 tick1=3000100 tick2=7000100 game_frame={i} paths=1")


def fixture(name, manifest, split):
    out=perf.RUNS/name
    (out/"p2").mkdir(parents=True)
    o=dict(id=name,route="title",width=1280,rate=1,paths=1,seconds=25,single=True,
           dual=False,require_dual=False,mgpu=False,split=split,flip=False,reverse=False,
           images=False,frames=None,fail_probe=False,stale=None,interpolate=False)
    b=perf.baseline
    script=b.parse_args([name,"--game",str(perf.EXE),"--disc",str(perf.ROOT/"inputs/DATA"),
                         "--mode","timing","--rate","1"])
    cmd,env=b.launch_args(script,out)
    env["SB4_P2_SPLIT"]=str(split)
    settings=b.settings(4,1280).replace("frame_interpolation = true","frame_interpolation = false")
    (out/"settings.toml").write_text(settings,encoding="utf-8")
    b.save(out/"plan.json",dict(options=o,command=cmd,env=env,dual=False,fallback=None,
                                 settings=settings,build=manifest,exe_sha256=manifest["exe"],
                                 input=dict(game_id="SB4E01",entry="0x80004050",dol_sha256=perf.DOL)))
    with (out/"frames.csv").open("w",encoding="utf-8",newline="") as file:
        writer=csv.DictWriter(file,fieldnames=frame(0))
        writer.writeheader()
        writer.writerows(frame(i) for i in range(1000))
    line="[trace] card's time (ms, medians): "+" ".join(f"{p} 2.25" for p in b.PASSES)
    logs=[f"[p2-device] worker=false pci=01:00.0 uuid={perf.CARDS['01:00.0']} luid=00000000000161a5 family=0 mirror=false",
          "[render] Vulkan on NVIDIA GeForce RTX 5090, picture 1.778:1, internal resolution 1280x720, 1x MSAA, presenting Some(MAILBOX)"]
    if split:
        logs.extend(timer(i) for i in range(1,1001))
    logs += [line]*4+["stopping after the requested time",f"[render] frame log written to {out/'frames.csv'}"]
    text="\n".join(logs)
    (out/"game.log").write_text(text,encoding="utf-8")
    b.save(out/"report.json",dict(mode="timing",dual=False,fallback=None,passed=True,exit_code=2,
                                   warp=b.warp_report(text,None),window=b.summarize_rows(out/"frames.csv",0),
                                   **b.trace_report(text)))
    return out


class Analysis(unittest.TestCase):
    def test_device_roles_and_release(self):
        labels=[f"[p2-device] worker=true pci=03:00.0 uuid={perf.CARDS['03:00.0']} luid=000000000001977e family=0 mirror=true",
                f"[p2-device] worker=false pci=01:00.0 uuid={perf.CARDS['01:00.0']} luid=00000000000161a5 family=0 mirror=true",
                "[p2-mirror] primary_device=0x1 queue=0x2 worker_device=0x3 queue=0x4 staging=separate",
                "[p2-mirror] ready master=01:00.0 worker=03:00.0 worker_surface=false worker_swapchain=false",
                "[p3-ready] primary=01:00.0 worker=03:00.0 reverse=false",
                "[p3-detach] reason=normal role=primary pci=01:00.0 drained=true",
                "[p3-detach] reason=normal role=worker pci=03:00.0 drained=true"]
        log="\n".join(labels)
        perf.check_devices(log,True)
        for bad in (log.replace("1977e","161a5"),log.replace("03:00.0","01:00.0"),
                    log.replace("reason=normal","reason=error"),"\n".join(labels[:-1])):
            with self.assertRaises(ValueError):
                perf.check_devices(bad,True)

    def test_bridge_records_match_wall_frames(self):
        text,options=dispatch_fixture()
        text=text.replace("audit=1","audit=0").replace("full=1","full=0")
        for i in (3,4):
            text=text.replace(f"trace_frame={i} game_frame={98+i}",
                              f"trace_frame={i} game_frame={99+i}")
        options["frames"]=None
        _,details=perf.dispatch_check.verify(text,options)
        rows=[dict(frame(i),game_frame=i+100,start_us=i*300000,end_us=(i+1)*300000) for i in range(4)]
        result=perf.window("dual",rows,details,100,103)
        self.assertEqual(result["transfer_bytes"]["total"],4*640*4*16)
        self.assertEqual(result["segments"],16)
        self.assertEqual(result["worst_second"]["frames"],3)

    def test_strict_window_and_durations(self):
        rows=[frame(i) for i in range(1000)]
        result=perf.window("full",rows,None,1,1000)
        self.assertEqual(result["gpu_ms"]["p95"],12.949)
        self.assertEqual(result["gpu_ms"]["p99"],12.989)
        self.assertEqual(result["shown_per_second"],50)
        self.assertEqual(result["worst_second"]["frames"],50)
        self.assertEqual(result["blended_records"],999)
        for bad in (rows[:-1],rows+[rows[-1]],rows[:2]+rows[3:],
                    [dict(rows[0],shown=0)]+rows[1:],[dict(rows[0],gpu_us=None)]+rows[1:]):
            with self.assertRaises(ValueError):
                perf.window("full",bad,None,1,1000)

    def test_stall_and_rolling_boundary(self):
        rows=[frame(i) for i in range(150)]
        for row in rows[50:]:
            row["start_us"]+=1_000_000
            row["end_us"]+=1_000_000
        self.assertEqual(perf.rolling(rows),dict(frames=0,offset_us=1_000_000,first=None,last=None))

    def test_dual_accounting(self):
        rows=[frame(i) for i in range(100)]
        draws=[dict(game_frame=i+1,trace_frame=i+101,trace_height=720,phase=0,bytes=7372800,
                    local_us=1000,tail_us=1200,worker_us=2000,worker_tail_us=500,host_wait_us=850,
                    ready_wait_us=800,consume_wait_us=50,merge_submit_us=950,segments=4) for i in range(100)]
        result=perf.window("dual",rows,draws,1,100)
        self.assertEqual(result["host_wait_ms"]["mean"],0.85)
        self.assertEqual(result["transfer_bytes"]["total"],737280000)
        self.assertAlmostEqual(result["payload_GBps"],0.36864)
        draws[-1]["trace_frame"]+=1
        with self.assertRaises(ValueError):
            perf.window("dual",rows,draws,1,100)

    def test_corrupt_split(self):
        opts=dict(rate=1,width=1280,paths=1,split=50)
        for a,b in (("slot=1","slot=3"),("tick1=3000100","tick1=3000200"),("phase=0","phase=1"),
                    ("split=360","split=359"),("audit=0","audit=1"),("trace_frame=1","trace_frame=2")):
            with self.assertRaises(ValueError):
                perf.split_samples(timer(1).replace(a,b),opts)

    def test_real_parser_on_synthetic_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            binary=root/"sb4-game.exe"
            binary.write_bytes(b"synthetic placeholder")
            manifest=dict(commit=perf.COMMIT,stable_emitters=True,exe=perf.digest(binary))
            perf.baseline.save(root/"manifest.json",manifest)
            with patch.multiple(perf,BUILD=root,RUNS=root/"runs",EXE=binary):
                first=fixture("one",manifest,0)
                second=fixture("two",manifest,50)
                groups={"full":["one"],"split":["two"]}
                spans=[(1,1000),(10,100)]
                result=perf.evaluate(groups,spans)
                self.assertEqual(result["windows"][0]["paired_median"]["split_vs_full"]["wall_speedup"],1)
                self.assertEqual(result["windows"][1]["rounds"][0]["runs"]["split"]["top_ms"]["mean"],3)
                for bad in ({"full":["one"],"dual":["two"]},{"split":["two"],"full":["two"]},
                            {"full":["one","three"],"split":["two"]}):
                    with self.assertRaises(ValueError):
                        perf.evaluate(bad,spans)
                path=first/"plan.json"
                plan=perf.read(path)
                for k,v in (("frames",[1]),("interpolate",True),("images",True),("reverse",True)):
                    perf.baseline.save(path,dict(plan,options=dict(plan["options"],**{k:v})))
                    with self.assertRaises(ValueError):
                        perf.inspect("full","one",manifest)
                perf.baseline.save(path,plan)
                perf.baseline.save(first/"p3-check.json",dict(passed=True,dual=False,readbacks=[],
                                    exe_sha256=manifest["exe"],fallback=None,digests={}))
                with self.assertRaisesRegex(ValueError,"digest"):
                    perf.inspect("full","one",manifest)
                path=second/"frames.csv"
                text=path.read_text()
                self.assertIn(",0,,10,",text)
                path.write_text(text.replace(",0,,10,",",0,0.5,10,",1),encoding="utf-8")
                with self.assertRaises(ValueError):
                    perf.inspect("split","two",manifest)
                binary.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError,"revision mismatch"):
                    perf.evaluate(groups,spans)

    def test_round_median(self):
        trial=lambda n: {"pairs":{"dual_vs_full":{"wall_speedup":n}}}
        self.assertEqual(perf.summarize([trial(.95),trial(1.05),trial(1.75)]),
                         {"dual_vs_full":{"wall_speedup":1.05}})


if __name__=="__main__":
    unittest.main()
