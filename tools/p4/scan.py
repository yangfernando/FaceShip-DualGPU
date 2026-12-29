"""One process, one captured P4 scene, several fixed P3 row partitions.

python -B tools/p4/scan.py ID --splits 50 56 59 62 65 --frame 4000 --paths 4
python -B tools/p4/scan.py --check ID
"""
import argparse
import csv
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import statistics
import subprocess
import sys
import time


spec=importlib.util.spec_from_file_location("_p4_scan_perf",Path(__file__).with_name("perf.py"))
perf=importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf)
launch=perf.launch
require,expect=perf.require,perf.expect
dispatch=perf.old.dispatch_check
# This is a private module loaded by perf.py, outside the existing P4 namespace.
build=launch.build
build.BUILD=build.ROOT/"build/p4-scan"
build.TARGET=build.BUILD/"target"
build.EXE=build.TARGET/"release/sb4-game.exe"
STAGES=("[p4-stage]","[p4-stage-end]")


def validate(a):
    launch.validate(a)
    require(a.require_dual and not any((a.audit,a.suite,a.flip,a.single)), "only normal dual timing is permitted")
    require(len(set(a.splits))==len(a.splits)>0 and a.split==a.splits[0]
            and all(type(n) is int and 1<=n<=99 for n in a.splits), "splits must be unique percentages 1..99")


def parse(argv):
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("id",nargs="?")
    parser.add_argument("--check",metavar="ID")
    parser.add_argument("--splits",type=int,nargs="+",default=[50,56,59,62,65])
    parser.add_argument("--route",choices=launch.p3.ROUTES,default="sky")
    for k,v in dict(width=3840,frame=4000,rate=1,paths=4,warmup=300,draws=1000,seed=1,timeout=650).items():
        parser.add_argument("--"+k,type=int,default=v)
    a=parser.parse_args(argv)
    if a.check is not None:
        require(a.id is None and len(argv)==(1 if "=" in argv[0] else 2) and
                re.fullmatch(launch.ID,a.check),"use --check ID alone")
        return a
    require(a.id is not None,"a fresh run ID is required")
    a.require_dual=True
    a.single=a.suite=a.audit=a.flip=False
    a.split=a.splits[0]
    validate(a)
    return a


def recipe(a,folder):
    settings,cmd,env,stage=launch.recipe(a,folder)
    env["SB4_P4_SPLITS"]=",".join(map(str,a.splits))
    return settings,cmd,env,stage


def capture(a):
    validate(a)
    folder=launch.RUNS/a.id
    folder.mkdir(exist_ok=False)
    report=dict(schema="faceship.p4.scan.launch.v1",passed=False,timeout=False,exit_code=None)
    try:
        manifest=launch.manifest()
        disc=launch.baseline.check_disc(launch.DISC)
        require(disc==dict(game_id="SB4E01",entry="0x80004050",dol_sha256=perf.old.DOL),"invalid game input")
        (folder/"nand").mkdir()
        settings,cmd,env,_=recipe(a,folder)
        (folder/"settings.toml").write_text(settings,encoding="utf-8")
        launch.baseline.save(folder/"plan.json",dict(options=vars(a),build=manifest,input=disc,
                             exe_sha256=manifest["exe"],settings=settings,command=cmd,env=env))
        opts=argparse.Namespace(**vars(a),reverse=False,fail_probe=False)
        report["probe"]=launch.p3.preflight(opts,folder)
        clean={k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
        clean.update(env)
        start=time.monotonic()
        try:
            with (folder/"game.log").open("xb") as stream:
                status=subprocess.run(cmd,cwd=folder,env=clean,stdout=stream,
                                      stderr=subprocess.STDOUT,timeout=a.timeout,check=False)
        except subprocess.TimeoutExpired:
            report["timeout"]=True
            raise
        finally:
            report["process_seconds"]=time.monotonic()-start
        report["exit_code"]=status.returncode
        require(status.returncode==0,"unexpected process exit")
        require(manifest["exe"]==build.digest(build.EXE),"scan binary replaced during execution")
        report["passed"]=True
    except Exception as error:
        report["error"]=str(error)
        raise
    finally:
        report["digests"]={p.name:build.digest(p) for p in folder.iterdir() if p.is_file()}
        launch.baseline.save(folder/"report.json",report)
    return folder


def markers(lines,a):
    special=("[p4-sweep]","[p4-sweep-complete]","[p4-cut]",*STAGES)
    points=[(i,line.split()[0],perf.fields(line)) for i,line in enumerate(lines) if line.startswith(special)]
    expected=["[p4-sweep]"]+["[p4-cut]",*STAGES]*len(a.splits)+["[p4-sweep-complete]"]
    require([tag for _,tag,_ in points]==expected,"missing or duplicate stages")
    for _,_,m in (points[0],points[-1]):
        expect(m,game_frame=a.frame,stages=len(a.splits))
    count=a.warmup+3*a.draws
    first=points[2][2]["first_row"]
    stages=[]
    prev=points[0][0]+1
    for index,split in enumerate(a.splits):
        (_,_,cut),(start,_,begin),(end,_,last)=points[1+3*index:4+3*index]
        offset=first+count*index
        expect(cut,split=split)
        expect(begin,game_frame=a.frame,mode=2,first_row=offset)
        expect(last,game_frame=a.frame,mode=2,first_row=offset,draws=count)
        require(not any(l.startswith(("[p3-","[p4-trace]","[p4-gpu]")) for l in lines[prev:start]),
                "work outside a stage")
        stages.append((split,start+1,end,offset))
        prev=end+1
    require(not any(l.startswith(tuple(dispatch.EVENTS)) for l in lines[prev:]),
            "late transport events after sweep")
    require(sum(line.startswith("[p4-trace]") for line in lines)==
            sum(line.startswith("[p4-gpu]") for line in lines)==2*count*len(stages),
            "missing or surplus fixed work evidence")
    return stages


class Coverage:
    """Track P3 serials and slot ownership over the whole scan, including the approach."""
    def __init__(self,a):
        self.a=a
        self.next=1
        self.last_game=0
        self.clocks={}

    def collect(self,lines,percent,traces):
        fixed={r["trace_frame"]:r for (_,worker),r in traces.items() if not worker}
        pending=[]
        batches={}
        timings={}
        for line in lines:
            if not line.startswith(tuple(dispatch.EVENTS)):
                continue
            kind,*tokens=line.split()
            r=dispatch.parse(kind,tokens)
            n=r["trace_frame"]
            if kind=="[p3-timing]":
                key=(n,r["worker"])
                require(n in batches and key not in timings and key[1] in (0,1),
                        "early, duplicate or wrong-device timestamp")
                timings[key]=r
                continue
            require(n==self.next,"trace serial gap or duplicate")
            pending.append((kind,r))
            require(len(pending)<=7,"too many segments")
            if kind=="[p3-dispatch]" and not r["worker"]:
                batches[n]=pending
                pending=[]
                self.next+=1
        require(not pending and len(timings)==2*len(batches),"missing segment or delayed query")
        require(max(fixed)==self.next-1 and set(fixed).issubset(batches),"unpaired trace range")
        result=[]
        for n,batch in batches.items():
            main=fixed.get(n)
            row=self.verify(n,batch,timings,percent,main)
            if main is not None:
                require(row["worker_slot"]==traces[main["seq"],1]["slot"],"worker slot mismatch")
                result.append(row)
        require(len(result)==len(fixed),"fixed work count differs from P3 dispatch")
        return result

    def verify(self,n,batch,timings,percent,main):
        a=self.a
        kinds=[tag for tag,_ in batch]
        require(kinds[-3:]==["[p3-dispatch]","[p3-bridge]","[p3-dispatch]"] and
                all(k=="[p3-segment]" for k in kinds[:-3]),"invalid band or bridge order")
        worker,bridge,primary=[row for _,row in batch[-3:]]
        game,h,w=primary["game_frame"],primary["trace_height"],primary["trace_width"]
        require(self.last_game<=game<=a.frame and 2<=h<=math.ceil(a.width*9*528/(16*456*a.rate))
                and w==a.width//a.rate,"game sequence or extents differ")
        self.last_game=game
        phase=perf.phase(a.rate,n)
        if main is not None:
            expect(main,game_frame=game,slot=primary["slot"],resources=bridge["resources"])
            require(h==math.ceil(main["rows"]/a.rate),"changed active row count")
            phase=main["phase"]
        cut=min(h-1,max(1,h*percent//100))
        segments=min(4,h-cut)
        budget=dict(game_frame=game,paths=a.paths,rate=a.rate,bounces=4,phase=phase)
        for role,device in enumerate((primary,worker)):
            pci=("01:00.0","03:00.0")[role]
            expect(device,**budget,worker=role,pci=pci,trace_width=w,trace_height=h,split_y=cut,
                   master_lo=0,master_hi=cut,worker_lo=cut,worker_hi=h,flip=0,full=0,audit=0,
                   dispatches=segments if role else 1)
            require(0<=device["slot"]<3,"bad renderer slot")
            t=timings[n,role]
            expect(t,game_frame=game,slot=device["slot"],pci=pci,audit=0)
            clock=dispatch.intervals(t)
            require(self.clocks.setdefault(role,clock)==clock,"clock drift")
        require(len(batch)==segments+3,"declared bands differ from dispatch count")
        for j,(_,r) in enumerate(batch[:-3]):
            expect(r,index=j,game_frame=game,slot=worker["slot"],
                   lo=cut+(h-cut)*j//segments,hi=cut+(h-cut)*(j+1)//segments)
        expect(bridge,**budget,slot=(n-1)%3,worker_f=worker["slot"],primary_f=primary["slot"],
               width=w,height=h,split=cut,reverse=0,segments=segments,bytes=w*(h-cut)*16)
        ready,consume=bridge["ready_wait_us"],bridge["consume_wait_us"]
        require(bridge["resources"]<2**64 and abs(ready+consume-bridge["host_wait_us"])<=0.001001
                and bridge["merge_submit_us"]>=ready and (n>3 or consume==0),"invalid host wait")
        return dict(bridge,worker_slot=worker["slot"],local_us=timings[n,0]["local_us"],
                    tail_us=timings[n,0]["tail_us"],worker_us=timings[n,1]["local_us"],
                    worker_tail_us=timings[n,1]["tail_us"])

def freeze_frames(rows,a,first):
    require(0<first<len(rows) and rows[first-1]["shown"]=="1"
            and int(rows[first-1]["game_frame"])==a.frame,"missing original frame")
    require(len(rows)==first+len(a.splits)*(a.warmup+3*a.draws),"incomplete fixed frame log")
    previous=int(rows[first-1]["end_us"])
    for row in rows[first:]:
        require(row["shown"]=="0" and row["t"]==row["upscale_us"]==""
                and int(row["game_frame"])==a.frame and int(row["present_us"])==0
                and int(row["uploads"])==int(row["upload_bytes"])==0, "unexpected presentation or upload")
        for k in ("start_us","end_us","cpu_us","wait_us","gpu_us","draws"):
            row[k]=int(row[k])
            require(row[k]>=0,"invalid frames.csv duration")
        require(row["gpu_us"]>0 and row["end_us"]>previous and row["end_us"]>=row["start_us"],
                "missing GPU result or invalid draw timing")
        previous=row["end_us"]
    draws={row["draws"] for row in rows[first:]}
    require(len(draws)==1 and min(draws)>0,"different raster draw counts")
    return min(draws)


def analyze(lines,a,rows,process_seconds):
    stages=markers(lines,a)
    raster=freeze_frames(rows,a,stages[0][3])
    tracker=Coverage(a)
    results=[]
    scene=None
    elapsed=0
    count=a.warmup+3*a.draws
    for i,(split,begin,end,offset) in enumerate(stages):
        identity,blocks,traces,gpu,_=perf.parse_fixed("\n".join(lines[begin:end]),a)
        require(blocks[0]["first_row"]==offset and identity["draws"]>=raster,"bad stage offset or raster count")
        identity["raster_draws"]=raster
        require(scene is None or identity==scene,"snapshot changed between cuts")
        scene=identity
        serial=traces[1,0]["trace_frame"]
        if i:
            require(serial==tracker.next,"trace sequence changed at cut")
        # Only the very first stage may contain delayed pre-freeze timestamp
        # records. All other events in the stage must refer to a frozen draw.
        for line in lines[begin:end]:
            if line.startswith(tuple(dispatch.EVENTS)) and not (i==0 and line.startswith("[p3-timing]")):
                match=re.search(r"\btrace_frame=(\d+)\b",line)
                require(match,"missing dispatch serial")
                tag=int(match[1])
                require(serial<=tag<serial+count,"unexpected unfrozen dispatch")
        extra=tracker.collect(lines[begin if i else 0:end],split,traces)
        for seq,band in enumerate(extra,1):
            main,worker=gpu[seq,0],gpu[seq,1]
            require(main["pre_us"]+main["bounce_us"]+main["post_us"]<=rows[offset+seq-1]["gpu_us"]+1.001,
                    "primary PT timings exceed frame")
            require(band["local_us"]+band["tail_us"]<=main["bounce_us"]+0.001 and
                    band["worker_us"]+band["worker_tail_us"]<=worker["bounce_us"]+0.001,
                    "P3 intervals exceed P4 bounce")
            for role,sample in enumerate((main,worker)):
                require((sample["bits"],sample["period_ns"])==tracker.clocks[role],"P3 and P4 clocks differ")
        measurements=[]
        for block in blocks:
            slot=block["first_row"]
            n=block["draws"]
            j=slot-offset
            timings={(k,role):gpu[j+k,role] for k in range(1,n+1) for role in (0,1)}
            part=perf.summarize_block(block,rows[slot:slot+n],timings,extra[j:j+n],True)
            measurements.append(part)
            elapsed+=block["wall_ns"]
        trials=measurements[1:]
        rates=[r["wall_fps"] for r in trials]
        results.append(dict(split=split,split_y=extra[0]["split"],first_trace=serial,last_trace=serial+count-1,
                            first_row=offset,warmup=measurements[0],trials=trials,wall_fps=rates,
                            median_wall_fps=statistics.median(rates),min_wall_fps=min(rates),max_wall_fps=max(rates)))
    require(elapsed<=process_seconds*1e9,"sweep exceeds recorded process duration")
    complete=[perf.fields(l.partition(" ")[2]) for l in lines if l.startswith("[p2-mirror] complete ")]
    require(complete==[dict(draws=len(rows),traces=tracker.next-1)],"missing mirror completion")
    best=max(results,key=lambda r:r["median_wall_fps"])
    return dict(scene=scene,stages=results,best_measured_split=best["split"],
                best_median_wall_fps=best["median_wall_fps"],
                formal_counts=a.warmup>=300 and a.draws>=1000)


def verify(folder):
    require(folder.resolve().parent==launch.RUNS.resolve() and re.fullmatch(launch.ID,folder.name),
            "invalid scan ID")
    plan=perf.old.read(folder/"plan.json")
    report=perf.old.read(folder/"report.json")
    a=argparse.Namespace(**plan["options"])
    validate(a)
    require(a.id==folder.name and a.check is None and report["schema"]=="faceship.p4.scan.launch.v1"
            and report["passed"] is True and report["timeout"] is False and report["exit_code"]==0
            and 0<report["process_seconds"]<=a.timeout+2,"invalid launch result")
    require(plan["build"]==launch.manifest() and plan["exe_sha256"]==plan["build"]["exe"]
            and plan["input"]==dict(game_id="SB4E01",entry="0x80004050",dol_sha256=perf.old.DOL),
            "wrong scan build or input")
    required={"game.log","frames.csv","plan.json","settings.toml","probe.json","devices.json",
              "probe.status.json","devices.status.json"}
    require(required.issubset(report["digests"]),"incomplete evidence")
    for filename,h in report["digests"].items():
        file=(folder/filename).resolve()
        require(file.parent==folder.resolve() and build.digest(file)==h,f"modified evidence {filename}")
    settings,cmd,env,stage=recipe(a,folder)
    require(settings==plan["settings"]==(folder/"settings.toml").read_text(encoding="utf-8")
            and cmd==plan["command"] and env==plan["env"],"configuration or route mismatch")
    text=(folder/"game.log").read_text(encoding="utf-8",errors="replace")
    faults=dispatch.FAULTS+("[p4-error]","[p2-readback]","[p4-audit]","[p4-suite]",
                           "stopping after the requested time","panicked at")
    require(not any(f in text for f in faults),"non-timing or fault markers")
    perf.old.check_devices(text,True)
    perf.old.check_probe(folder,vars(a),report)
    renderer=launch.baseline.trace_report(text)
    launch.baseline.verify_renderer(dict(renderer,pt_observed="[p4-trace]" in text),a.width)
    require(len(renderer["vulkan"])==2 and renderer["vulkan"][0]["present"]=="None"
            and renderer["vulkan"][1]["present"] in ("Some(MAILBOX)","Some(IMMEDIATE)"),
            "wrong output device or presentation")
    warp=launch.baseline.warp_report(text,stage)
    if stage:
        name,rest=stage.split(":")
        scenario,when=map(int,rest.split("@f"))
        require(warp["issued"]==[dict(stage=name,frame=when)] and len(warp["selected"])==1
                and warp["selected"][0]["scenario"]==scenario,"stage mismatch")
    with (folder/"frames.csv").open(encoding="utf-8-sig",newline="") as stream:
        rows=list(csv.DictReader(stream))
    summary=analyze(text.splitlines(),a,rows,report["process_seconds"])
    return dict(schema="faceship.p4.scan.v1",passed=True,options=vars(a),exe_sha256=plan["exe_sha256"],
                report_sha256=build.digest(folder/"report.json"),warp=warp,**summary)


def main(argv):
    a=parse(argv)
    folder=launch.RUNS/a.check if a.check else capture(a)
    summary=verify(folder)
    path=folder/"scan.json"
    if a.check:
        if path.exists():
            require(perf.old.read(path)==summary,"saved scan differs from raw evidence")
    else:
        with path.open("x",encoding="utf-8") as file:
            json.dump(summary,file,ensure_ascii=False,indent=2,allow_nan=False)
            file.write("\n")
    for r in summary["stages"]:
        print(f"split={r['split']} median={r['median_wall_fps']:.4f} wall_fps={r['wall_fps']}")
    print("Best measured fixed cut",summary["best_measured_split"],summary["best_median_wall_fps"])
    print("Raw evidence verified",folder)


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError,subprocess.TimeoutExpired) as exc:
        sys.exit(f"FAIL: {exc}")

