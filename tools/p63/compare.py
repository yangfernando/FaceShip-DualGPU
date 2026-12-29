"""Matched P6.2, P6.3 and single-GPU controls on one snapshot. No presentation or interpolation."""
import argparse
import contextlib
import io
import importlib.util
import json
import re
import statistics
import sys
import build
import check

spec=importlib.util.spec_from_file_location("p63_driver",build.P41/"run.py")
driver=importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
driver.launch.build=driver.build=build
driver.SCHEMA="faceship.p63.frozen.v1"
require=driver.require
make=driver.launch.recipe
BASE, EARLY, SINGLE = "p62", "p63", "single_split"
TARGET=1.60


def order(a):
    rows=[]
    for i,cut in enumerate(a.cuts):
        dual=(EARLY,BASE) if bool(i%2)^a.reorder else (BASE,EARLY)
        rows.extend((cut,mode) for mode in dual)
    return rows+[(cut,SINGLE) for cut in a.cuts]


def recipe(a, folder):
    config, command, env, stage=make(a,folder)
    env.update(SB4_P41_BENCH="1",SB4_P41_MODE="both",SB4_P41_MODES="both",
               SB4_P62="1",SB4_P63="1",SB4_P63_CUTS=",".join(map(str,a.cuts)),
               SB4_P63_REORDER=str(int(a.reorder)),SB4_LOCAL_WORKER="1",
               SB4_P4_BOUNCES="4",SB4_P5_FG="0")
    return config,command,env,stage


def validate(a):
    driver.launch.validate(a)
    require(a.require_dual and not a.single and a.rate==1 and not a.flip and
            not a.audit and not a.full and not a.suite and a.modes==[mode for cut,mode in order(a) if mode!=SINGLE]
            and 1<=len(a.cuts)<=8 and len(set(a.cuts))==len(a.cuts) and a.split==a.cuts[0]
            and all(1<=n<=99 for n in a.cuts),"bad comparison settings")


def measure(log, a):
    def events(section,token):
        return [dict(s.split("=",1) for s in line.split()[1:]) for line in section.splitlines()
                if line.startswith("["+token+"] ")]
    n=a.warmup+3*a.draws
    parts=log.split("[p63-stage] ")[1:]
    require(len(parts)==len(order(a)) and "[p62-error]" not in log and "[p63-error]" not in log,"stage mismatch")
    queues=check.audit.records(log,"p41-queue",("worker",))
    results={}
    ident=None
    for i,part in enumerate(parts):
        cut,mode=order(a)[i]
        dual=int(mode!=SINGLE)
        early=int(mode==EARLY)
        require(part.startswith(f"index={i} split={cut} dual={dual} early={early}\n"),"incorrect mode")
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
        for r in bridge:
            expected=int(r["width"])*(int(r["height"])-int(r["split"]))*24
            require(expected==int(r["bytes"]) and int(r["split"])==int(r["height"])*cut//100 and r["segments"]=="4","wrong payload")
        results.setdefault(str(cut),{})[mode]=dict(fps=fps,median=statistics.median(fps),gpu=elapsed,
                bytes_per_draw=int(bridge[0]["bytes"]) if bridge else 0)
    fastest_single=max(v[SINGLE]["median"] for v in results.values())
    for item in results.values():
        require(item[EARLY]["bytes_per_draw"]==item[BASE]["bytes_per_draw"], "changed payload")
        speed=item[EARLY]["median"]
        item["vs_p62"]=speed/item[BASE]["median"]
        item["vs_single"]=speed/item[SINGLE]["median"]
        item["vs_fastest_single"]=speed/fastest_single
        item["target_met"]=item["vs_single"]>=TARGET
    return dict(blocks=results,order=order(a),target=TARGET,scene=ident[0][-4:],
                fastest_single=fastest_single,best_split=max(results,key=lambda k:results[k][EARLY]["median"]))


def replay(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid ID")
    out=driver.RUNS/name
    report,plan=(json.loads((out/f).read_text(encoding="utf-8")) for f in ("report.json","plan.json"))
    require(report["passed"] and report["schema"]==driver.SCHEMA and
            report["digests"]["game.log"]==build.digest(out/"game.log") and
            report["digests"]["plan.json"]==build.digest(out/"plan.json"),"invalid report")
    a=argparse.Namespace(**plan["options"])
    validate(a)
    data=measure((out/"game.log").read_text(encoding="utf-8",errors="replace"),a)
    driver.baseline.save(out/"comparison.json",data)
    print(json.dumps(data,indent=2))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("id")
    p.add_argument("--check",action="store_true")
    p.add_argument("--cuts",type=int,nargs="+",default=[56,54,58])
    p.add_argument("--reorder",action="store_true",help="swap early vs regular order within each pair")
    for option,value in dict(paths=4,frame=4000,width=3840,warmup=40,draws=100).items():
        p.add_argument("--"+option,type=int,default=value)
    p.add_argument("--route",default="sky")
    args=p.parse_args()
    if not args.check:
        driver.recipe=recipe
        driver.order=order
        driver.validate=validate
        a=argparse.Namespace(**{k:v for k,v in vars(args).items() if k!="check"},seed=1,rate=1,flip=False,
                            split=args.cuts[0],modes=[m for _,m in order(args) if m!=SINGLE],audit=False,full=False,require_dual=True,single=False,suite=False,timeout=300)
        # Suppress the P4.1 driver's hint. The P6.3 contract is checked below.
        with contextlib.redirect_stdout(io.StringIO()):
            driver.run(a)
    replay(args.id)
