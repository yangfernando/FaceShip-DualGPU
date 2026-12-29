"""Matched native lighting modes and single-GPU reference on one snapshot. No presentation or interpolation."""
import argparse
import contextlib
import io
import importlib.util
import json
import re
import statistics
import sys
import build
import subcheck
import opaque_check
import csv
import math
from collections import Counter
from check import p63 as check, geometry, Bands, direct_time, verify_wire, verify_prune
from balance import Balance

spec=importlib.util.spec_from_file_location("p61_driver",build.P41/"run.py")
driver=importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
driver.launch.build=driver.build=build
driver.SCHEMA="faceship.p61.frozen.v1"
require=driver.require
make=driver.launch.recipe
SINGLE = "single"
TARGET=1.65


def order(a):
    return [(int(mode.partition("@")[2] or a.split),mode) for mode in a.variants]+[(a.split,SINGLE)]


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
               SB4_P62="1",SB4_P63="1",SB4_ADAPTIVE="1",SB4_P64="1",SB4_P67="1",SB4_P67_SEGMENTS="1",SB4_P67_COMPACT="0",SB4_P67_LOG="1",
               SB4_P67_PACE="native",SB4_P67_STAGES=",".join(a.variants),
               SB4_LOCAL_WORKER="1",
               SB4_P4_BOUNCES="4",SB4_P5_FG="0")
    if a.motion:
        if a.route=="cove":
            command+=["--stick","0,0@f4440"]
        for frame in range(4500,15301,180):
            command.extend(["--press",f"A@f{frame}"])
    env["SB4_P67_SECONDARY"]="1"
    if "opaque_bounce" in json.loads((build.BUILD/"manifest.json").read_text()):
        env["SB4_P67_OPAQUE"]="0"
    if a.profile_gpu:
        env["SB4_P66"]="1"
    return config,command,env,stage


def validate(a):
    driver.launch.validate(a)
    require(a.require_dual and not a.single and a.rate==1 and not a.flip and
            not a.audit and not a.full and not a.suite and a.modes==[mode for cut,mode in order(a) if mode!=SINGLE]
            and 1<=a.split<=99 and 1<=len(set(a.variants))==len(a.variants)<=20
            and all(re.fullmatch("[SRD]?[zh]?[abdt]?[sco](1|2|4|8|16|32|64)(?:x(?:1|2|4|8|16|32))?(?:@[1-9][0-9]?)?",v) and not re.fullmatch("[SRD]?[zh]?[dt][sco][12]([x@].*)?",v) for v in a.variants) and a.draws>=10,"bad comparison settings")


def host_costs(scope,a,dual,elapsed):
    keys=("block","draw","worker")
    for tag in ("find","commands"):
        samples=check.audit.records(scope,"p61-"+tag,keys)
        expected={(b,i,role) for b in range(4) for i in range(a.draws if b else a.warmup)
                  for role in range(dual+1)}
        require(samples.keys()==expected and all(r["game_frame"]==a.frame and
                type(r["ns"]) is int and r["ns"]>=0 for r in samples.values()),"unpaired CPU measurements")
        for role in range(dual+1):
            durations=[r["ns"]/1000 for (b,_,k),r in samples.items() if b and role==k]
            elapsed[role][tag+"_us"]=statistics.median(durations)
            elapsed[role][tag+"_p95_us"]=percentile(durations,.95)


def measure(log, a, frame_rows):
    def events(section,token):
        return [dict(s.split("=",1) for s in line.split()[1:]) for line in section.splitlines()
                if line.startswith("["+token+"] ")]
    n=a.warmup+3*a.draws
    parts=log.split("[p64-stage] ")[1:]
    require(len(parts)==len(order(a)) and "[p62-error]" not in log and "[p63-error]" not in log and "[p64-error]" not in log and "[p67-error]" not in log and "[p66-probe]" not in log,"stage mismatch")
    queues=check.audit.records(log,"p41-queue",("worker",))
    results={}
    ident=None
    for i,part in enumerate(parts):
        cut,mode=order(a)[i]
        dual=int(mode!=SINGLE)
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
        original_mode=mode
        scene=mode.startswith(("S","D"))
        raster=mode.startswith(("R","D"))
        prune=verify_prune(scope,scene,raster)
        mode=mode[1:] if scene or raster else mode
        hybrid=mode.startswith("h")
        compressed=mode.startswith(("z","h"))
        mode=mode[1:] if compressed else mode
        wire=verify_wire(scope,compressed,hybrid=hybrid)
        moving=mode.startswith(("a","b","d","t"))
        current=moving
        require(len(plans)==n*int(moving) and len(policy)==n*int(current),"missing or unexpected schedules")
        lighting=check.audit.records(scope,"p67-direct",("trace_frame","worker"))
        require(len(lighting)==2*n*dual,"missing lighting submissions")
        specialized=check.audit.records(scope,"p67-opaque",("trace_frame","worker"))
        require(len(specialized)==2*n*dual*int(a.specialized),"missing variant markers")
        sub=check.audit.records(scope,"p67-secondary",("trace_frame","worker"))
        require(len(sub)==2*n*dual*int(a.subdivide),"incomplete secondary dispatches")
        variant,_,target=mode.partition("@")[0].lstrip("abdt").partition("x")
        dynamic=mode.startswith(("t","d"))
        fast=mode.startswith(("t","b"))
        adaptive=check.audit.records(scope,"p68-plan")
        balance=check.audit.records(scope,"p68-balance")
        light=check.audit.records(scope,"p68-direct",("trace_frame","worker"))
        require(len(adaptive)==n*dynamic and len(balance)==n*fast and len(light)==2*n*dynamic,
                "incomplete P6.8 telemetry")
        slow= Bands(int(variant[1:])) if dynamic else None
        counts=Counter()
        prev=None
        splits=[]
        switches=0
        feedback=0
        last=cut
        used=set()
        per_block=[]
        for j,r in enumerate(bridge):
            seq=int(r["trace_frame"])
            expected=int(r["width"])*(int(r["height"])-int(r["split"]))*24
            segments=[int(variant[1:])]*2
            if fast:
                info,event=policy[seq,],balance[seq,]
                check.match(event,game_frame=a.frame,feedback=plans[seq,]["feedback"],flip=0)
                if info["reset"]:
                    fast_model=Balance()
                    filtered,share,streak,direction,moved=float(cut),cut,0,0,seq
                if info["feedback"]:
                    filtered,share,streak,direction=fast_model.step(cut,filtered,share,
                        float(info["error_pp"]),streak,direction,seq-moved,info,event,parsed)
                    if share!=last:
                        moved=seq
                else:
                    fast_model.verify_idle(info,event)
                require(share==info["percent"] and abs(filtered-float(info["filtered"]))<.00001,
                        "fast controller replay mismatch")
            if dynamic:
                row=adaptive[seq,]
                p=plans[seq,]
                check.match(row,game_frame=a.frame,feedback=p["feedback"],reset=p["reset"])
                vals=[row["primary"],row["worker"]]
                if p["reset"]:
                    require(vals==segments and row["used"]==0,"bands not reset")
                else:
                    require(prev and all(v in (4,8,16,32,64) and v in (u,u*2,u//2)
                                        for u,v in zip(prev,vals)),"invalid step")
                    if vals!=prev:
                        require(row["used"]==1,"change without direct data")
                if row["used"]:
                    require(p["feedback"]>0,"missing direct feedback")
                    for role,field in enumerate(("primary_us","worker_us")):
                        x=light[p["feedback"],role]
                        require(abs(float(row[field])-float(x["direct_us"]))<.002,"direct source mismatch")
                require(tuple(vals)==slow.advance(policy[seq,],row),"slow controller replay mismatch")
                prev=segments=vals
            if j>=a.warmup:
                counts["/".join(map(str,segments))]+=1
            for role in (0,1):
                job=lighting[seq,role]
                if dynamic:
                    x=light[seq,role]
                    slow.times[seq,role]=direct_time(x,parsed["p3-timing"][seq,role])
                    delta=(int(x["tick1"])-int(x["tick0"]))%(1<<int(x["bits"]))
                    us=delta*float(x["period_ns"])/1000
                    require(0<us<1e6 and abs(us-float(x["direct_us"]))<.002 and
                            x["slot"]==job["slot"] and int(x["game_frame"])==a.frame,"bad direct timestamp")
                expected_job=geometry(a.width,int(r["height"]),int(r["split"]),int(r["height"]),
                                      segments[role],variant[0] in "co",role)
                check.match(job,**expected_job,audit=0,reference=0,game_frame=a.frame)
                if a.specialized:
                    check.match(specialized[seq,role], **opaque_check.expected(variant.startswith("o"),role,False),
                                slot=job["slot"],game_frame=a.frame)
                if a.subdivide:
                    lo,hi=(int(r["split"]),int(r["height"])) if role else (0,int(r["split"]))
                    expected_sub=subcheck.geometry(lo,hi,4 if role else 1,int(target or "1"))
                    check.match(sub[seq,role], **expected_sub,game_frame=a.frame,slot=job["slot"])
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
        timers=events(scope,"p66-gpu")
        require(len(timers)==n*(dual+1)*int(a.profile_gpu) and not events(scope,"p66-probe"),"wrong timing samples or extra workload")
        for role in range((dual+1)*int(a.profile_gpu)):
            costs=[]
            for g in timers:
                if int(g["worker"])!=role or int(g["block"])==0: continue
                ticks=list(map(int,g["ticks"].split(",")))
                us=((ticks[6]-ticks[5])%(1<<int(g["bits"])))*float(g["period_ns"])/1000
                require(0<us<1e6 and int(g["audit"])==0,"invalid direct timing")
                costs.append(us)
            require(len(costs)==a.draws*3,"incomplete direct timings")
            elapsed[role]["direct_lighting_us"]=statistics.median(costs)
        # Skip warmup for wire totals, using the exact same measured traces as FPS.
        measured={int(x["trace_frame"]) for x in bridge[a.warmup:]}
        raw=sum(int(x["bytes"]) for x in bridge[a.warmup:])
        packets=[x for x in events(scope,"p610-wire") if int(x["trace_frame"]) in measured]
        sent=raw+sum(int(x["bytes"])-int(x["raw"]) for x in packets)
        require(len(packets)==4*len(measured)*compressed,"incorrect packet count")
        wire.update(measured_raw=raw,measured_sent=sent,avg_bytes=sent/(3*a.draws),
                    saved_pct=(1-sent/raw)*100 if raw else 0)
        if dual:
            tails=[float(x["tail_us"]) for (seq,role),x in parsed["p3-timing"].items()
                   if seq in measured and role==0]
            wire.update(tail_p95_ms=percentile(tails,.95)/1000,tail_ms=statistics.median(tails)/1000)
        host_costs(scope,a,dual,elapsed)
        cpus=events(scope,"p66-cpu")
        require(len(cpus)==n*(dual+1)*int(a.profile_gpu),"incomplete CPU timestamps")
        for role in range((dual+1)*int(a.profile_gpu)):
            seqs={r["trace_frame"] for r in clocks if int(r["worker"])==role and int(r["block"])>0}
            rows=[r for r in cpus if int(r["worker"])==role and r["trace_frame"] in seqs]
            require(len(rows)==len(seqs)==3*a.draws,"missing paired CPU trace")
            for label,lo,hi in [("after_trace_us","trace_end_us","recorded_us"),
                                ("trace_host_us","trace_begin_us","trace_end_us")]:
                durations=[int(x[hi])-int(x[lo]) for x in rows]
                require(min(durations)>=0,"time reversal in CPU markers")
                elapsed[role][label]=statistics.median(durations)
        results[original_mode]=dict(prune=prune,wire=wire,fps=fps,median=statistics.median(fps),gpu=elapsed,base=cut,
                           intervals=intervals(frame_rows,blocks,a),rows=Counter(splits),
                           bands=counts,plans=per_block,switches=switches,feedback=feedback)
    for k,item in results.items():
        item["vs_single"]=item["median"]/results[SINGLE]["median"]
        item["target_met"]=item["vs_single"]>=TARGET
        if k!=SINGLE:
            control=k[1:] if k.startswith(("S","R","D")) else "to16"
            if control in results:
                item["vs_control"]=item["median"]/results[control]["median"]
    return dict(blocks=results,order=order(a),target=TARGET,scene=ident[0][-4:])


def replay(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid ID")
    out=driver.RUNS/name
    report,plan=(json.loads((out/f).read_text(encoding="utf-8")) for f in ("report.json","plan.json"))
    require(report["passed"] and report["schema"]==driver.SCHEMA and
            report["digests"]["game.log"]==build.digest(out/"game.log") and
            report["digests"]["plan.json"]==build.digest(out/"plan.json"),"invalid report")
    a=argparse.Namespace(**plan["options"])
    a.profile_gpu=getattr(a,"profile_gpu",False)
    a.motion=getattr(a,"motion",False)
    a.specialized="SB4_P67_OPAQUE" in plan["env"]
    a.subdivide="SB4_P67_SECONDARY" in plan["env"]
    validate(a)
    require(a.profile_gpu==(plan["env"].get("SB4_P66")=="1"),"diagnostic mode mismatch")
    require(report["digests"]["frames.csv"]==build.digest(out/"frames.csv"),"changed frame clock")
    with (out/"frames.csv").open(newline="",encoding="utf-8-sig") as file:
        frame_rows=list(csv.DictReader(file))
    data=measure((out/"game.log").read_text(encoding="utf-8",errors="replace"),a,frame_rows)
    path=out/"comparison.json"
    if path.exists():
        require(json.loads(path.read_text(encoding="utf-8"))==json.loads(json.dumps(data)),"comparison archive differs")
    else:
        driver.baseline.save(path,data)
    for key,v in data["blocks"].items():
        print(key,round(v["median"],3),"FPS",round(v["vs_single"],5),"x single",
              "P95",v["intervals"]["p95_ms"],"ms","delta",round(100*(v.get("vs_control",1)-1),2),"%","reuse",v["prune"]["reused"],"extra",v["prune"]["extra"],"clip",v["prune"]["clipped"])


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("id")
    p.add_argument("--check",action="store_true")
    p.add_argument("--profile-gpu",action="store_true",help="also collect optional P6.6 CPU/GPU timings")
    p.add_argument("--split",type=int,default=54)
    p.add_argument("--motion",action="store_true",help="match post-entry P6.5 inputs")
    p.add_argument("--variants",nargs="+",default="to16 Sto16 Rto16 Dto16".split(),help="S=scene R=raster D=both. z=sparse both, h=sparse specular. s=standard c=compacted probes o=compact plus opaque queries. prefix a=P64 b=fast d=bands t=both, x suffix sets secondary dispatch count and @NN overrides initial split")
    for option,value in dict(paths=4,frame=4200,width=3840,warmup=20,draws=54).items():
        p.add_argument("--"+option,type=int,default=value)
    p.add_argument("--route",default="cove")
    args=p.parse_args()
    if not args.check:
        driver.recipe=recipe
        driver.order=order
        driver.validate=validate
        a=argparse.Namespace(**{k:v for k,v in vars(args).items() if k!="check"},seed=1,rate=1,flip=False,
                            modes=[m for _,m in order(args) if m!=SINGLE],audit=False,full=False,require_dual=True,single=False,suite=False,timeout=300)
        # Suppress the P4.1 driver's hint. The P6.1 contract is checked below.
        with contextlib.redirect_stdout(io.StringIO()):
            driver.run(a)
    replay(args.id)
