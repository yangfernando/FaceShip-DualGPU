"""Recheck fixed-scene GPU evidence and compare three equal-work blocks.

python -B tools/p4/perf.py --full F --split S50 --dual D50 D55 --out runs/p4-pair/perf.json
Add --audit for a separate, untimed image comparison. --check ID validates a single run.
"""
import argparse
import csv
import importlib.util
import json
import math
from pathlib import Path
import re
import statistics
import sys

spec=importlib.util.spec_from_file_location("_p4_launch", Path(__file__).with_name("run.py"))
launch=importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
old=launch.check3
require=launch.require
stats=old.stats


def fields(line):
    kind,*items=line.split()
    row={}
    for token in items:
        key,sep,raw=token.partition("=")
        require(sep and raw and key not in row, f"invalid {kind} token {token}")
        if key in ("signature","geometry","around","specular"):
            require(re.fullmatch("[0-9a-f]{16}",raw),f"invalid {key} digest")
            value=raw
        elif key=="pci":
            value=raw
        elif key.endswith("_us") or key=="period_ns":
            value=float(raw)
            require(math.isfinite(value) and value>=0, f"invalid {key}")
        else:
            require(raw.isascii() and raw.isdigit(), f"invalid {kind} integer {token}")
            value=int(raw)
        row[key]=value
    return row


def expect(row, **values):
    for k,v in values.items():
        require(row.get(k)==v, f"{k} expected {v}, got {row.get(k)} at seq {row.get('seq')}")


def phase(rate,seed):
    return (0,3,1,2)[seed%4] if rate==2 else 0


def gpu_ticks(row):
    bits,period=row["bits"],row["period_ns"]
    require(1<=bits<=64 and 0<period<=1e6, "invalid GPU clock")
    ticks=[row[f"tick{i}"] for i in range(4)]
    require(all(0<=tick<2**64 for tick in ticks), "invalid timestamp")
    for i,k in enumerate(("pre_us","bounce_us","post_us")):
        us=((ticks[i+1]-ticks[i])%(1<<bits))*period/1000
        require(0<=us<1e7 and abs(row[k]-us)<=0.000001, f"incorrect {k} timestamp delta")
        require(us>0 or (row["worker"]==1 and k=="post_us"), f"empty GPU interval {k}")
    return bits,period


def parse_fixed(text,a):
    """Sort delayed GPU results by seq. Draw submissions must be in strict block order."""
    header=completion=None
    blocks,trace,gpu,audits=[],{}, {}, []
    n=a.warmup+3*a.draws
    roles=(1,0) if a.require_dual else (0,)
    layout=[(b,i) for b in range(4) for i in range(a.warmup if b==0 else a.draws)]
    clocks={}
    identity=None
    serial_base=None
    for line in text.splitlines():
        if not line.startswith("[p4-"):
            continue
        kind=line.split()[0]
        if kind not in ("[p4-begin]","[p4-block]","[p4-complete]","[p4-trace]","[p4-gpu]","[p4-audit]"):
            continue
        r=fields(line)
        if kind=="[p4-begin]":
            require(header is None and not trace, "repeated fixed-work session")
            output=min(a.width,1920)
            expect(r,game_frame=a.frame,warmup=a.warmup,blocks=3,draws=a.draws,offscreen=1,
                   swapchain_present=0,devices=len(roles),output_width=output,output_height=output*9//16)
            header=r
            continue
        require(header is not None, "work before start marker")
        if kind=="[p4-block]":
            b=len(blocks)
            offset=0 if b==0 else a.warmup+(b-1)*a.draws
            count=a.warmup if b==0 else a.draws
            expect(r,block=b,game_frame=a.frame,draws=count,offscreen=1,swapchain_present=0,
                   first_row=header["first_row"]+offset,devices=len(roles),outputs=count)
            require(b<4 and len(trace)==(offset+count)*len(roles), "incomplete work before block fence")
            require(0<r["elapsed_ns"]==r["wall_ns"]-r["pump_ns"] and r["wall_ns"]<=a.timeout*1e9,
                    "invalid wall and polling accounting")
            blocks.append(r)
        elif kind=="[p4-complete]":
            require(completion is None and len(blocks)==4, "incomplete or duplicated block sequence")
            expect(r,game_frame=a.frame,warmup=a.warmup,blocks=3,draws=a.draws)
            completion=r
        elif kind=="[p4-trace]":
            seq=len(trace)//len(roles)+1
            role=roles[len(trace)%len(roles)]
            require(seq<=n and completion is None, "unexpected extra draw")
            b,i=layout[seq-1]
            require(len(blocks)==b, "draw belongs to wrong block")
            if serial_base is None:
                serial_base=r["trace_frame"]
                require(serial_base>0, "invalid first trace")
            seed=a.seed+i
            expect(r,seq=seq,block=b,draw=i,game_frame=a.frame,trace_frame=serial_base+seq-1,
                   worker=role,pci=("01:00.0","03:00.0")[role],width=a.width,rate=a.rate,
                   paths=a.paths,bounces=4,seed=seed,phase=phase(a.rate,seed),
                   audit=int(a.audit and b==1 and i==0 and role==0),history_reset=int(i==0),
                   resources=header["resources"])
            require(r["slot"]<3 and 0<r["rows"]<=math.ceil(a.width*9*528/(16*456))
                    and min(r["corners"],r["records"],r["draws"])>0 and r["resources"]<2**64,
                    "invalid scene, resource or draw counts")
            scene={k:r[k] for k in ("geometry","signature","width","rows","records","corners","draws","resources")}
            if identity is None:
                identity=scene
            require(identity==scene, f"scene or GPU mirror changed at seq={seq}, role={role}: {scene}")
            trace[seq,role]=r
        elif kind=="[p4-gpu]":
            key=r["seq"],r["worker"]
            require(key in trace and key not in gpu,"orphan or duplicate P4 query")
            expect(r,**{k:trace[key][k] for k in ("slot","pci","block","draw","trace_frame")})
            clock=gpu_ticks(r)
            require(clocks.setdefault(key[1],clock)==clock, "timestamp scale changed")
            gpu[key]=r
        else:
            audits.append(r)
    require(completion and len(trace)==n*len(roles) and gpu.keys()==trace.keys(),
            "incomplete PT draws, GPU timing or completion")
    require(len(audits)==int(a.audit),"audit count differs from run mode")
    if audits:
        img=audits[0]
        w,h=math.ceil(a.width/a.rate),math.ceil(identity["rows"]/a.rate)
        expect(img,seq=a.warmup+1,block=1,draw=0,width=w,height=h,pixels=w*h)
        require(0<img["hits"]<=w*h and 0<img["nonzero"]<=w*h
                and img["around"] and img["specular"], "empty audit output")
    return identity, blocks, trace, gpu, audits


def transport_rows(text,a,trace):
    """Check P4's seed phase before projecting it onto P3's serial-based phase schema."""
    if not a.split:
        require("[p2-split]" not in text and "[p3-dispatch]" not in text,"unexpected partition")
        return []
    serials={r["trace_frame"]:r for (seq,role),r in trace.items() if not role}
    bias=min(serials)-1 if a.suite and not a.require_dual else 0
    projected=[]
    wanted=("[p3-dispatch] ","[p3-bridge] ") if a.require_dual else ("[p2-split] ",)
    for line in text.splitlines():
        if line.startswith(wanted):
            r=fields(line)
            serial=r["trace_frame"]
            require(not bias or serial in serials, "stale or foreign split timestamp")
            if serial in serials:
                target=serials[serial]
                expect(r,game_frame=a.frame,phase=target["phase"])
                if line.startswith("[p3-bridge] "):
                    expect(r,resources=target["resources"])
                else:
                    expect(r,audit=0)
                    role=r["worker"]
                    require(role in (0,1), "unknown transport role")
                    expect(r,slot=trace[target["seq"],role]["slot"])
                # The single split stage starts after the dual trace serials.
                # Check raw IDs first, then supply the contiguous local numbering
                # expected by the legacy P2 split log validator.
                if bias:
                    line=re.sub(r"\btrace_frame=\d+\b",f"trace_frame={serial-bias}",line)
                line=re.sub(r"\bphase=\d+\b",f"phase={phase(a.rate,serial-bias)}",line)
        projected.append(line)
    log="\n".join(projected)
    if a.require_dual:
        _,all_rows=old.dispatch_check.verify(log,vars(a))
    else:
        all_rows=old.split_samples(log,vars(a))
    require(len(all_rows)==max(serials)-bias,"unexpected trace after frozen draw or missing timestamps")
    result=[]
    for serial,target in serials.items():
        d=all_rows[serial-bias-1]
        expect(d,trace_frame=serial-bias,game_frame=a.frame,trace_height=math.ceil(target["rows"]/a.rate))
        if a.require_dual:
            expect(d,primary_slot=target["slot"],worker_slot=trace[target["seq"],1]["slot"])
        result.append(dict(d,trace_frame=serial,phase=target["phase"]))
    return result

def frame_rows(path,a,blocks,stage=None):
    with path.open(encoding="utf-8-sig",newline="") as stream:
        all_rows=list(csv.DictReader(stream))
    offset=blocks[0]["first_row"]
    previous="1" if stage in (None,2) else "0"
    require(0<offset<=len(all_rows) and all_rows[offset-1]["shown"]==previous
            and int(all_rows[offset-1]["game_frame"])==a.frame,
            "missing displayed frame or preceding stage")
    count=a.warmup+3*a.draws
    require(len(all_rows)==offset+count*(1+(stage or 0)), "missing, extra or trailing frame log rows")
    rows=all_rows[offset:offset+count]
    prior_end=int(all_rows[offset-1]["end_us"])
    for r in rows:
        require(int(r["game_frame"])==a.frame and r["shown"]=="0" and r["t"]==""
                and r["upscale_us"]=="" and int(r["present_us"])==0
                and int(r["uploads"])==0 and int(r["upload_bytes"])==0,
                "presented, interpolated, uploading or wrong frame")
        for key in ("gpu_us","cpu_us","wait_us","start_us","end_us","draws"):
            r[key]=int(r[key])
            require(r[key]>=0,f"negative {key}")
        require(r["gpu_us"]>0 and r["draws"]>0 and r["end_us"]>=r["start_us"]
                and r["end_us"]>prior_end, "empty draw or reversed clock")
        prior_end=r["end_us"]
    return rows,len(all_rows)


def summarize_block(meta,frames,gpu,extra,dual):
    n=meta["draws"]
    end_times=[r["end_us"] for r in frames]
    require((end_times[-1]-frames[0]["start_us"])*1000<=meta["wall_ns"]+10_000,
            "wall duration shorter than frame log interval")
    result=dict(block=meta["block"],draws=n,first_row=meta["first_row"],
                wall_ns=meta["wall_ns"],pump_ns=meta["pump_ns"],elapsed_ns=meta["elapsed_ns"],
                wall_fps=n*1e9/meta["wall_ns"],ms_per_draw=meta["wall_ns"]/n/1e6,
                primary_frame_gpu_ms=stats(f["gpu_us"] for f in frames),
                cpu_ms=stats(f["cpu_us"] for f in frames),wait_ms=stats(f["wait_us"] for f in frames))
    if n>1:
        result["submit_interval_ms"]=stats(y-x for x,y in zip(end_times,end_times[1:]))
    for role in range(1+int(dual)):
        samples=[gpu[i,role] for i in range(1,n+1)]
        times={k+"_ms":stats(r[k+"_us"] for r in samples) for k in ("pre","bounce","post")}
        times["pt_total_ms"]=stats(r["pre_us"]+r["bounce_us"]+r["post_us"] for r in samples)
        result["worker" if role else "primary"]=times
    if extra:
        names=("host_wait","ready_wait","consume_wait","merge_submit","local","tail",
               "worker","worker_tail") if dual else ("top","bottom")
        result["bands"]={k+"_ms":stats(r[k+"_us"] for r in extra) for k in names}
        if dual:
            payload=sum(r["bytes"] for r in extra)
            result["transfer_bytes"]=payload
            result["bytes_per_draw"]=payload/n
            result["effective_GBps"]=payload/meta["wall_ns"]
    return result


def inspect(name,manifest):
    require(re.fullmatch(launch.ID,name),"invalid ID")
    out=(launch.RUNS/name).resolve()
    require(out.parent==launch.RUNS.resolve(), "outside runs")
    plan,report=[old.read(out/file) for file in ("plan.json","report.json")]
    require(plan["build"]==manifest and plan["exe_sha256"]==manifest["exe"]
            and plan["input"]==dict(game_id="SB4E01",entry="0x80004050",dol_sha256=old.DOL),
            "different build or input")
    a=argparse.Namespace(**plan["options"])
    launch.validate(a)
    require(a.id==name and report["schema"]=="faceship.p4.launch.v1"
            and report["passed"] is True and report["timeout"] is False and report["exit_code"]==0
            and report["dual"] is a.require_dual and report["audit"] is a.audit
            and 0<report["process_seconds"]<=a.timeout+2, "wrong or failed run")
    required={"game.log","frames.csv","plan.json","settings.toml"}
    if a.require_dual:
        required.update(("probe.json","devices.json","probe.status.json","devices.status.json"))
    require(required.issubset(report["digests"]), "missing launch input digests")
    for filename,h in report["digests"].items():
        file=(out/filename).resolve()
        require(file.parent==out and launch.build.digest(file)==h, f"modified evidence {filename}")
    config,cmd,env,stage=launch.recipe(a,out)
    require(plan["command"]==cmd and plan["env"]==env and
            plan["settings"]==config==(out/"settings.toml").read_text(encoding="utf-8"),
            "launcher arguments, environment or settings mismatch")
    text=(out/"game.log").read_text(encoding="utf-8",errors="replace")
    check=launch.launch_status(text,a,stage)
    require(all(report.get(k)==v for k,v in check.items()),"launch evidence differs from game.log")
    if a.require_dual:
        old.check_probe(out,vars(a),report)
    if a.suite:
        return inspect_suite(out,a,text,plan,report)
    require("[p4-suite]" not in text and "[p4-stage]" not in text,"unexpected suite records")
    return inspect_stage(out,a,text,plan,report)


def inspect_stage(out,a,text,plan,report,stage=None):
    name=a.id if stage is None else a.id+":"+("full","split","dual")[stage]
    scene,blocks,traces,gpu,audits=parse_fixed(text,a)
    frames,all_count=frame_rows(out/"frames.csv",a,blocks,stage)
    raster={r["draws"] for r in frames}
    require(len(raster)==1 and max(raster)<=scene["draws"], "raster work changed across repeated draws")
    scene["raster_draws"]=frames[0]["draws"]
    if a.require_dual:
        completed=re.findall(r"^\[p2-mirror\] complete draws=(\d+) traces=(\d+)$",text,re.M)
        require(len(completed)==1 and int(completed[0][0])==blocks[0]["first_row"]+len(frames),
                "missing or wrong mirror completion")
    extra=transport_rows(text,a,traces)
    for seq,row in enumerate(frames,1):
        primary=gpu[seq,0]
        pt=sum(primary[k+"_us"] for k in ("pre","bounce","post"))
        require(pt<=row["gpu_us"]+1.001,f"PT ticks exceed primary GPU frame at {seq}")
        if extra:
            d=extra[seq-1]
            local,tail=("local_us","tail_us") if a.require_dual else ("top_us","bottom_us")
            require(d[local]+d[tail]<=primary["bounce_us"]+0.001,
                    f"partition timing exceeds bounce interval at {seq}")
            if a.require_dual:
                require(d["worker_us"]+d["worker_tail_us"]<=gpu[seq,1]["bounce_us"]+0.001,
                        f"worker partition exceeds bounce interval at {seq}")
    require(sum(b["wall_ns"] for b in blocks)<=report["process_seconds"]*1e9,
            "fixed work duration exceeds run time")
    base=blocks[0]["first_row"]
    result=dict(id=name,mode="dual" if a.require_dual else "split" if a.split else "full",
                split=a.split,flip=a.flip,configuration={
                    k:getattr(a,k) for k in ("frame","route","width","paths","rate","seed","warmup","draws")},
                scene=scene,exe_sha256=plan["exe_sha256"],input=plan["input"],
                trace_start=traces[1,0]["trace_frame"],trace_count=len(frames),
                offscreen=True,audit=a.audit,report_sha256=launch.build.digest(out/"report.json"))
    if audits:
        result["readback"]=audits[0]
    else:
        metrics=[]
        for block in blocks:
            offset=block["first_row"]-base
            n=block["draws"]
            samples={(j,role):gpu[offset+j,role] for j in range(1,n+1)
                     for role in range(1+int(a.require_dual))}
            metrics.append(summarize_block(block,frames[offset:offset+n],samples,extra[offset:offset+n],
                                           a.require_dual))
        result.update(warmup=metrics[0],trials=metrics[1:],
                      median_wall_fps=statistics.median(m["wall_fps"] for m in metrics[1:]),
                      formal_counts=(a.warmup>=300 and a.draws>=1000))
    return result


def suite_stages(text,a):
    lines=text.splitlines()
    markers=[(i,line.split()[0],fields(line)) for i,line in enumerate(lines) if
             line.startswith(("[p4-suite] ","[p4-stage] ","[p4-stage-end] ","[p4-suite-complete] "))]
    require([tag for _,tag,_ in markers]==["[p4-suite]"]+["[p4-stage]","[p4-stage-end]"]*3+[
            "[p4-suite-complete]"], "wrong suite boundaries or stage count")
    for m in (markers[0],markers[-1]):
        expect(m[2],game_frame=a.frame,stages=3)
    count=a.warmup+3*a.draws
    base=markers[1][2]["first_row"]
    start=0
    stages=[]
    all_time=0
    for idx,mode in enumerate((2,1,0)):
        first,_,begin=markers[idx*2+1]
        last,_,end=markers[idx*2+2]
        offset=base+idx*count
        expect(begin,mode=mode,game_frame=a.frame,first_row=offset)
        expect(end,mode=mode,game_frame=a.frame,first_row=offset,draws=count)
        if idx:
            require(not any(l.startswith(("[p3-","[p2-split]","[p4-")) for l in lines[start:first]),
                    "delayed evidence escaped preceding stage")
        stage=lines[first+1:last]
        headers=[fields(l) for l in stage if l.startswith("[p4-begin] ")]
        require(len(headers)==1 and headers[0]["first_row"]==offset,"stage offset mismatch")
        all_time+=sum(fields(l)["wall_ns"] for l in stage if l.startswith("[p4-block] "))
        if mode==2:
            # Include pre-freeze P3 draws, their delayed timestamps, and the final
            # mirror counts. P3 never submits another draw after this stage.
            stage=lines[:first]+stage+[l for l in lines[last:] if l.startswith("[p2-mirror] complete")]
        else:
            require(not any(l.startswith(("[p3-","[p2-mirror]","[p2-readback]")) for l in stage),
                    "worker activity in a single-card stage")
        stages.append((mode,"\n".join(stage)))
        start=last+1
    forbidden=("[p3-segment]","[p3-bridge]","[p3-dispatch]","[p3-timing]","[p2-split]",
               "[p4-gpu]","[p4-trace]","[p4-block]","[p4-audit]")
    require(not any(l.startswith(forbidden) for l in lines[start:]),"unretired stage evidence at shutdown")
    return stages,all_time


def inspect_suite(out,a,text,plan,report):
    stages,elapsed=suite_stages(text,a)
    require(elapsed<=report["process_seconds"]*1e9,"suite duration exceeds process")
    runs=[]
    for mode,body in stages:
        options=argparse.Namespace(**vars(a))
        options.require_dual=mode==2
        options.single=mode!=2
        options.flip=a.flip and mode==2
        options.split=a.split if mode else 0
        result=inspect_stage(out,options,body,plan,report,mode)
        if runs:
            require(result["trace_start"]==runs[-1]["trace_start"]+runs[-1]["trace_count"],
                    "global trace discontinuity while changing mode")
        runs.append(result)
    ratios=compare(runs[::-1],a.audit)
    return dict(id=a.id,mode="suite",audit=a.audit,runs=runs,comparison=ratios,
                stage_order=["dual","split","full"])


def pair(ref,trial):
    wall=[b["wall_fps"]/a["wall_fps"] for a,b in zip(ref["trials"],trial["trials"],strict=True)]
    return dict(reference=ref["id"],speedups=wall,median=statistics.median(wall),minimum=min(wall))


def compare(results,audit):
    full=results[0]
    require(full["mode"]=="full" and len(results)>1,"need a full reference and a comparison")
    by_split={}
    for run in results:
        require(run["audit"] is audit and run["configuration"]==full["configuration"]
                and run["input"]==full["input"] and run["exe_sha256"]==full["exe_sha256"],
                f"{run['id']} mode, build, seed, scene selection or budget mismatch")
        changes=[k for k in full["scene"] if full["scene"][k]!=run["scene"].get(k)]
        require(not changes,f"{run['id']} scene mismatch in {changes}: {run['scene']} vs {full['scene']}")
        if audit:
            require(run["readback"]==full["readback"],f"{run['id']} audit mismatch")
        if run["mode"]=="split":
            require(run["split"] not in by_split,"duplicate single split baseline")
            by_split[run["split"]]=run
    if audit:
        return {"identical_readback":True}
    ratios={}
    for run in results[1:]:
        data={"vs_full":pair(full,run)}
        if run["mode"]=="dual" and run["split"] in by_split:
            data["vs_same_split"]=pair(by_split[run["split"]],run)
        ratios[run["id"]]=data
    return ratios


def evaluate(args):
    groups={"full":[args.full] if args.full else [],"split":args.split or [],"dual":args.dual or []}
    pairs=[(name,mode) for mode,ids in groups.items() for name in ids]
    if args.check:
        require(not pairs,"--check does not accept comparison groups")
        pairs=[(name,None) for name in args.check]
    if args.suite:
        require(not pairs,"--suite cannot be mixed with other inputs")
        pairs=[(name,"suite") for name in args.suite]
    require(pairs and len({name for name,_ in pairs})==len(pairs), "missing or duplicated run")
    manifest=launch.manifest()
    runs=[]
    for name,mode in pairs:
        try:
            run=inspect(name,manifest)
            require(mode is None or run["mode"]==mode, "unexpected run mode")
            require(run["audit"] is args.audit,"--audit mismatch")
            runs.append(run)
        except (OSError,ValueError,TypeError,KeyError,IndexError) as e:
            raise ValueError(f"{name}: {e}") from e
    if args.suite:
        combined={r["id"]:r["comparison"] for r in runs}
        runs=[s for r in runs for s in r["runs"]]
    else:
        combined=None if args.check else compare(runs,args.audit)
    return dict(schema="faceship.p4.perf.v1",passed=True,audit=args.audit,runs=runs,comparison=combined,
                notes=["Frozen scene only. Each block contains complete offscreen draws, without game simulation or display pacing.",
                       "wall_fps uses raw block wall_ns including window polling. elapsed_ns subtracts pump_ns and is diagnostic only.",
                       "Per-draw primary GPU times omit any worker lead. GPU clocks on separate devices are not directly subtracted.",
                       "submit_interval_ms samples host submission intervals, not display or GPU completion.",
                       "Audits are independent runs. No timing ratios are derived from a run with a readback."])


def main(argv):
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument("--full")
    for k in ("split","dual","check","suite"):
        p.add_argument("--"+k,nargs="+",action="extend",metavar="ID")
    p.add_argument("--audit",action="store_true")
    p.add_argument("--out",type=Path)
    args=p.parse_args(argv)
    result=evaluate(args)
    if args.out:
        out=args.out.resolve()
        require(out.parent.parent==launch.RUNS.resolve() and not out.parent.exists()
                and re.fullmatch(launch.ID,out.parent.name) and out.suffix==".json",
                "choose runs/<new-id>/<name>.json")
        out.parent.mkdir()
        with out.open("x",encoding="utf-8") as file:
            json.dump(result,file,ensure_ascii=False,indent=2,allow_nan=False)
            file.write("\n")
        print(out)
        for r in result["runs"]:
            print(r["id"],"audit" if args.audit else "suite" if r["mode"]=="suite"
                  else [round(m["wall_fps"],3) for m in r["trials"]])
        print(json.dumps(result["comparison"]))
    else:
        print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as e:
        sys.exit(f"FAIL: {e}")

