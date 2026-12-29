"""Paired offscreen diagnostic stages on one snapshot. No presentation or interpolation."""
import argparse
import contextlib
import io
import importlib.util
import json
import re
import statistics
import sys
import build
import csv
import math
from collections import Counter
from check import p63 as check

spec=importlib.util.spec_from_file_location("p66_driver",build.P41/"run.py")
driver=importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
driver.launch.build=driver.build=build
driver.SCHEMA="faceship.p66.frozen.v1"
require=driver.require
make=driver.launch.recipe
SINGLE = "single"
PROBES = ("reference","hit_guide","no_shadow")

def order(a):
    rows=[(a.split,k) for k in ("plain","fixed","adaptive")]
    if a.probes:
        rows.extend((a.split,k) for k in PROBES)
    return (rows[::-1] if a.reorder else rows)+[(a.split,SINGLE),(0,"whole")]


def percentile(values,p):
    return sorted(values)[math.ceil(p*len(values))-1]


def intervals(frame_rows,blocks,a):
    # Compare successive primary GPU completions *within* each measured
    # block. Exclude only the interval crossing the drain between blocks.
    samples=[]
    for b in blocks[1:]:
        first=int(b["first_row"])
        rows=frame_rows[first:first+a.draws]
        require(len(rows)==a.draws and all(r["shown"]=="0" and int(r["game_frame"])==a.frame
                for r in rows),"incorrect frame window")
        end=[int(r["gpu_end_us"]) for r in rows]
        samples.extend((b-a)/1000 for a,b in zip(end,end[1:]))
    require(len(samples)==3*(a.draws-1) and min(samples)>0,"bad GPU completion stamps")
    return dict(count=len(samples),median_ms=statistics.median(samples),p95_ms=percentile(samples,.95),
                p99_ms=percentile(samples,.99),worst_ms=max(samples))


def recipe(a, folder):
    config, command, env, stage=make(a,folder)
    env.update(SB4_P41_BENCH="1",SB4_P41_MODE="both",SB4_P41_MODES="both",
               SB4_P62="1",SB4_P63="1",SB4_ADAPTIVE="1",SB4_P64="1",SB4_P66="1",SB4_P66_PROBES=str(int(a.probes)),
               SB4_P64_REORDER=str(int(a.reorder)),SB4_LOCAL_WORKER="1",
               SB4_P4_BOUNCES="4",SB4_P5_FG="0")
    return config,command,env,stage


def validate(a):
    driver.launch.validate(a)
    require(a.require_dual and not a.single and a.rate==1 and not a.flip and
            not a.audit and not a.full and not a.suite and a.modes==[mode for cut,mode in order(a) if mode not in (SINGLE,"whole")]
            and 1<=a.split<=99 and a.draws>=10,"bad comparison settings")


def measure(log, a, frame_rows):
    def events(section,token):
        return [dict(s.split("=",1) for s in line.split()[1:]) for line in section.splitlines()
                if line.startswith("["+token+"] ")]
    n=a.warmup+3*a.draws
    parts=log.split("[p64-stage] ")[1:]
    require(len(parts)==len(order(a)) and "[p62-error]" not in log and "[p63-error]" not in log and "[p64-error]" not in log and "[p66-error]" not in log,"stage mismatch")
    queues=check.audit.records(log,"p41-queue",("worker",))
    results={}
    ident=None
    for i,part in enumerate(parts):
        cut,mode=order(a)[i]
        dual=int(mode not in (SINGLE,"whole"))
        early=dual
        require(part.startswith(f"index={i} split={cut} dual={dual} name={mode}\n"),"incorrect mode")
        scope=part.split("[p41-stage-end] ",1)[0]
        stages=events(scope,"p41-stage")
        require(len(stages)==1 and int(stages[0]["mode"])==dual*2 and
                int(stages[0]["split"])==cut and int(stages[0]["dual"])==dual,"wrong queue/split")
        blocks=events(scope,"p4-block")
        require(len(blocks)==4,"incomplete timed blocks")
        fps=[]
        for j,r in enumerate(blocks):
            count=a.draws if j else a.warmup
            expected=dict(block=j,game_frame=a.frame,draws=count,offscreen=1,swapchain_present=0,
                          devices=dual+1,outputs=count)
            require(all(int(r[k])==v for k,v in expected.items()) and
                    int(r["wall_ns"])-int(r["pump_ns"])==int(r["elapsed_ns"])>0,"invalid fixed block")
            if j:
                fps.append(count*1e9/int(r["elapsed_ns"]))
        traces=events(scope,"p4-trace")
        clocks=events(scope,"p4-gpu")
        require(len(traces)==len(clocks)==n*(dual+1),"missing trace or GPU time")
        elapsed=[]
        for role in range(dual+1):
            t=[r for r in traces if int(r["worker"])==role]
            c=[r for r in clocks if int(r["worker"])==role]
            require(len(t)==len(c)==n,"unpaired GPU roles")
            for r in t:
                expected=dict(game_frame=a.frame,width=a.width,paths=a.paths,bounces=4,rate=1,phase=0,audit=0)
                require(all(int(r[k])==v for k,v in expected.items()),"unmatched budget")
            key=[tuple(r[k] for k in ("block","draw","seed","history_reset","signature","geometry","resources","rows","records")) for r in t]
            if ident is None:
                ident=key
            require(key==ident,"scene/seed mismatch")
            require({r["trace_frame"] for r in t}=={r["trace_frame"] for r in c},"unmatched timestamps")
            elapsed.append({k:statistics.median(float(r[k]) for r in c if int(r["block"])>0)
                            for k in ("pre_us","bounce_us","post_us")})
        dma=events(scope,"p41-dma")
        require(len(dma)==2*n*dual, "incomplete DMA measurement")
        extra=events(scope,"p63-early")
        require(len(extra)==early*2*n, "wrong early submission count")
        if dual:
            parsed={tag:check.audit.records(scope,tag,("trace_frame","worker"))
                    for tag in ("p3-timing","p41-dma","p63-early")}
            principal=check.audit.records(scope,"p3-bridge")
            for role in (0,1):
                measured={c["trace_frame"] for c in clocks if int(c["worker"])==role and int(c["block"])>0}
                copies=[c for c in dma if int(c["worker"])==role and c["trace_frame"] in measured]
                require(len(copies)==len(measured)==a.draws*3 and all(c["mode"]=="2" for c in copies),"wrong transfer mode")
                def timing(c):
                    seq=int(c["trace_frame"])
                    key=(seq,role)
                    row=check.sample(parsed["p41-dma"][key],parsed["p63-early"].get(key),
                                     parsed["p3-timing"][key],principal[seq,],queues[role,],role,2)
                    row["unhidden_us"]=row["total_copy_us"]-row["total_overlap_us"]
                    return row
                spans=[timing(c) for c in copies]
                for label in ("total_copy_us","total_overlap_us","unhidden_us","direct_us","direct_overlap_us"):
                    elapsed[role][label]=statistics.median(c[label] for c in spans)
                elapsed[role]["overlap_fraction"]=sum(c["total_overlap_us"] for c in spans)/sum(c["total_copy_us"] for c in spans)
        transfers=events(scope,"p62-transfer")
        bridge=events(scope,"p3-bridge")
        require(len(transfers)==dual*n and len(bridge)==dual*n,"wrong transport count")
        plans=check.audit.records(scope,"p44-plan")
        policy=check.audit.records(scope,"p64-plan")
        moving=mode in ("legacy","adaptive","offset")
        current=mode in ("adaptive","offset")
        require(len(plans)==n*int(moving) and len(policy)==n*int(current),"missing or unexpected schedules")
        splits=[]
        switches=0
        feedback=0
        last=cut
        used=set()
        per_block=[]
        for j,r in enumerate(bridge):
            seq=int(r["trace_frame"])
            expected=int(r["width"])*(int(r["height"])-int(r["split"]))*24
            pct=cut
            if moving:
                p=plans[seq,]
                pct=p["percent"]
                require(p["game_frame"]==a.frame and p["base"]==cut and p["split_y"]==int(r["split"])
                        and 1<=pct<=99,"bad plan")
                if current:
                    check.match(policy[seq,],game_frame=a.frame,epoch=p["epoch"],percent=pct,
                                split_y=p["split_y"],feedback=p["feedback"],reset=p["reset"],audit=0)
                if p["reset"]:
                    require(pct==cut and p["feedback"]==0,"unclean history reset")
                    used.clear()
                else:
                    require(abs(pct-last)<=2,"partition jumped")
                    if pct!=last:
                        require(p["feedback"]>0,"change without feedback")
                        switches+=1
                if p["feedback"]:
                    t=p["feedback"]
                    require(t not in used and 0<seq-t<=12 and plans[t,]["epoch"]==p["epoch"] and
                            all((t,k) in parsed["p3-timing"] and (t,k) in parsed["p41-dma"] for k in (0,1)),
                            "invalid feedback")
                    if current:
                        d=parsed["p41-dma"][t,0]
                        bits=int(d["bits"])
                        delta=int(d["copy_ticks"].split(",")[-1])-int(d["bounce_ticks"].split(",")[-1])
                        gap=((delta+(1<<(bits-1)))%(1<<bits)-(1<<(bits-1)))*float(d["period_ns"])/1000
                        require(abs(gap-float(policy[seq,]["gap_us"]))<.001,"feedback timing mismatch")
                    used.add(t)
                    feedback+=1
            require(expected==int(r["bytes"]) and int(r["split"])==int(r["height"])*pct//100 and r["segments"]=="4","wrong payload")
            last=pct
            if j>=a.warmup:
                splits.append(pct)
        if dual:
            for j in range(3):
                group=splits[j*a.draws:(j+1)*a.draws]
                per_block.append(dict(first=group[0],last=group[-1],history=Counter(group)))
        results[mode]=dict(fps=fps,median=statistics.median(fps),gpu=elapsed,base=cut,
                           intervals=intervals(frame_rows,blocks,a),rows=Counter(splits),
                           plans=per_block,switches=switches,feedback=feedback)
    control=results["plain"]["median"]
    observed=results["fixed"]["median"]
    return dict(blocks=results,order=order(a),scene=ident[0][-4:],
                instrumentation_pct=(observed/control-1)*100,
                split_vs_whole=results["single"]["median"]/results["whole"]["median"],
                diagnostic_only=True)


def replay(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid ID")
    out=driver.RUNS/name
    report,plan=(json.loads((out/f).read_text(encoding="utf-8")) for f in ("report.json","plan.json"))
    require(report["passed"] and report["schema"]==driver.SCHEMA and
            report["digests"]["game.log"]==build.digest(out/"game.log") and
            report["digests"]["plan.json"]==build.digest(out/"plan.json"),"invalid report")
    a=argparse.Namespace(**plan["options"])
    validate(a)
    require(report["digests"]["frames.csv"]==build.digest(out/"frames.csv"),"changed frame clock")
    with (out/"frames.csv").open(newline="",encoding="utf-8-sig") as file:
        frame_rows=list(csv.DictReader(file))
    data=measure((out/"game.log").read_text(encoding="utf-8",errors="replace"),a,frame_rows)
    driver.baseline.save(out/"comparison.json",data)
    for key,v in data["blocks"].items():
        print(key,round(v["median"],3),"probe only" if key in PROBES else "FPS",
              "P95",v["intervals"]["p95_ms"],"ms",v["rows"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("id")
    p.add_argument("--check",action="store_true")
    p.add_argument("--split",type=int,default=54)
    p.add_argument("--probes",action=argparse.BooleanOptionalAction,default=True)
    p.add_argument("--reorder",action="store_true",help="reverse the dual phases")
    for option,value in dict(paths=4,frame=4200,width=3840,warmup=24,draws=64).items():
        p.add_argument("--"+option,type=int,default=value)
    p.add_argument("--route",default="cove")
    args=p.parse_args()
    if not args.check:
        driver.recipe=recipe
        driver.order=order
        driver.validate=validate
        a=argparse.Namespace(**{k:v for k,v in vars(args).items() if k!="check"},seed=1,rate=1,flip=False,
                            modes=[m for _,m in order(args) if m not in (SINGLE,"whole")],audit=False,full=False,require_dual=True,single=False,suite=False,timeout=300)
        # Suppress the P4.1 driver's hint. The P6.6 contract is checked below.
        with contextlib.redirect_stdout(io.StringIO()):
            driver.run(a)
    replay(args.id)
