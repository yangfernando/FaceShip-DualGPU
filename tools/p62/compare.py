"""Three short matched tests on a single snapshot. No presentation or interpolation."""
import argparse
import contextlib
import io
import importlib.util
import json
import re
import statistics
import sys
import build

spec=importlib.util.spec_from_file_location("p62_driver",build.P41/"run.py")
driver=importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
driver.launch.build=driver.build=build
driver.SCHEMA="faceship.p62.frozen.v1"
require=driver.require
make=driver.launch.recipe
MODES=("bounce_only","direct_split","single_split")


def recipe(a, folder):
    config, command, env, stage=make(a,folder)
    env.update(SB4_P41_BENCH="1",SB4_P41_MODE="both",SB4_P41_MODES="both",
               SB4_P62="1",SB4_P62_COMPARE="1",SB4_LOCAL_WORKER="1",
               SB4_P4_BOUNCES="4",SB4_P5_FG="0")
    return config,command,env,stage


def validate(a):
    driver.launch.validate(a)
    require(a.require_dual and not a.single and a.rate==1 and not a.flip and
            not a.audit and not a.full and not a.suite and a.modes==list(MODES[:2]),"bad comparison settings")


def measure(log, a):
    def events(section,token):
        return [dict(s.split("=",1) for s in line.split()[1:]) for line in section.splitlines()
                if line.startswith("["+token+"] ")]
    def number(row,key):
        return int(row[key])
    n=a.warmup+3*a.draws
    parts=log.split("[p62-stage] ")[1:]
    require(len(parts)==3 and "[p62-error]" not in log,"stage mismatch")
    results={}
    ident=None
    for i,part in enumerate(parts):
        dual=int(i!=2)
        direct=int(i==1)
        require(part.startswith(f"index={i} dual={dual} direct={direct}\n"),"incorrect mode")
        scope=part.split("[p41-stage-end] ",1)[0]
        stages=events(scope,"p41-stage")
        require(len(stages)==1 and int(stages[0]["mode"])==dual*2 and
                int(stages[0]["split"])==a.split and int(stages[0]["dual"])==dual,"wrong queue/split")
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
        if dual:
            for role in (0,1):
                measured={c["trace_frame"] for c in clocks if int(c["worker"])==role and int(c["block"])>0}
                copies=[c for c in dma if int(c["worker"])==role and c["trace_frame"] in measured]
                require(len(copies)==len(measured)==a.draws*3 and all(c["mode"]=="2" for c in copies),"wrong transfer mode")
                elapsed[role].update({k:statistics.median(float(c[k]) for c in copies)
                                      for k in ("copy_us","overlap_us")})
        transfers=events(scope,"p62-transfer")
        bridge=events(scope,"p3-bridge")
        require(len(transfers)==direct*n and len(bridge)==dual*n,"wrong transport count")
        for r in bridge:
            expected=int(r["width"])*(int(r["height"])-int(r["split"]))*(16+8*direct)
            require(expected==int(r["bytes"]) and r["segments"]=="4","wrong payload")
        results[MODES[i]]=dict(fps=fps,median=statistics.median(fps),gpu=elapsed,
                bytes_per_draw=int(bridge[0]["bytes"]) if bridge else 0)
    speed=results["direct_split"]["median"]
    return dict(blocks=results,vs_bounce=speed/results["bounce_only"]["median"],
                vs_single=speed/results["single_split"]["median"],scene=ident[0][-4:])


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
    for option,value in dict(paths=4,frame=4000,width=3840,split=56,warmup=40,draws=100).items():
        p.add_argument("--"+option,type=int,default=value)
    p.add_argument("--route",default="sky")
    args=p.parse_args()
    if not args.check:
        driver.recipe=recipe
        driver.order=lambda a:list(MODES)
        driver.validate=validate
        a=argparse.Namespace(**{k:v for k,v in vars(args).items() if k!="check"},seed=1,rate=1,flip=False,
                            modes=list(MODES[:2]),audit=False,full=False,require_dual=True,single=False,suite=False,timeout=300)
        # Suppress the P4.1 driver's hint. The P6.2 contract is checked below.
        with contextlib.redirect_stdout(io.StringIO()):
            driver.run(a)
    replay(args.id)
