"""Recompute the time intersection of ray work and the four copies on each GPU."""
import argparse
from collections import defaultdict
import importlib.util
import json
import math
import re
import statistics
import sys

from build import P3, ROOT, digest


def require(valid, msg):
    if not valid:
        raise ValueError(msg)


def fields(line):
    result = {}
    for token in line.split()[1:]:
        key, sep, value = token.partition("=")
        require(sep and key not in result, "malformed event")
        result[key] = value
    return result


def decode_pairs(raw, start, bits, n):
    values = [int(x) for x in raw.split(",")]
    require(len(values)==2*n and all(0<=x<1<<64 for x in values), "bad timestamp count")
    relative = [((v-start+(1<<(bits-1)))%(1<<bits))-(1<<(bits-1)) for v in values]
    require(relative == sorted(relative), "out-of-order timestamps on one queue")
    return list(zip(relative[::2],relative[1::2]))


def intersection(r):
    worker = int(r["worker"])
    bits, period = int(r["bits"]), float(r["period_ns"])
    n = int(r["segments"])
    require(0<bits<=64 and 0<period<=1e6 and 1<=n<=4 and worker in (0,1), "clock/role")
    first = int(r["bounce_ticks"].partition(",")[0])
    bounce = decode_pairs(r["bounce_ticks"],first,bits,n if worker else 1)
    copies = decode_pairs(r["copy_ticks"],first,bits,n)
    scale = period / 1000
    duration = lambda pairs: sum(b-a for a,b in pairs)*scale
    overlap = sum(max(0,min(b,y)-max(a,x)) for a,b in bounce for x,y in copies)*scale
    values = {"bounce_us":duration(bounce),"copy_us":duration(copies),"overlap_us":overlap}
    for k,v in values.items():
        require(0<=v<1e7 and abs(v-float(r[k]))<1e-5, f"invalid {k} at {r['trace_frame']}")
    if worker:
        require(all(c>=b for (_,b),(c,_) in zip(bounce,copies)), "export before producer")
    return values


def summarize(values):
    def dist(k):
        x=sorted(v[k]/1000 for v in values)
        return dict(mean=statistics.fmean(x),p50=statistics.median(x),p95=x[math.ceil(0.95*len(x))-1])
    copy = dist("copy_us")
    overlap = dist("overlap_us")
    require(copy["mean"]>0,"empty copy")
    return dict(n=len(values),bounce_ms=dist("bounce_us"),copy_ms=copy,overlap_ms=overlap,
                fraction=overlap["mean"]/copy["mean"],
                overlapped=sum(v["overlap_us"]>0 for v in values))


def validate_live(out):
    previous=sys.modules.get("run")
    try:
        import live
        sys.modules["run"]=live
        spec=importlib.util.spec_from_file_location("p3verify",P3/"verify.py")
        mod=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        report=mod.evaluate(out)
        require(report["passed"], "live full/merged result mismatch")
        return report
    finally:
        if previous is None:
            sys.modules.pop("run",None)
        else:
            sys.modules["run"]=previous


def check(out):
    plan=json.loads((out/"plan.json").read_text(encoding="utf-8-sig"))
    report=json.loads((out/"report.json").read_text(encoding="utf-8-sig"))
    require(report["passed"] and report["exit_code"] in (0,2),"failed launch")
    bench=plan["env"].get("SB4_P41_BENCH")=="1"
    prior=validate_live(out) if not bench else None
    data=(out/"game.log").read_text(encoding="utf-8",errors="replace")
    require("[p41-error]" not in data and "[crash]" not in data and "[p3-error]" not in data,"GPU failure")
    modes={"serial":0,"primary":1,"both":2}
    initial=modes[plan["env"]["SB4_P41_MODE"]]
    queues,events,links,stages,images={},{},{},{},set()
    stage=None
    for line in data.splitlines():
        tag=line.partition(" ")[0]
        if tag not in ("[p41-queue]","[p41-image]","[p41-dma]","[p3-bridge]","[p41-stage]",
                       "[p41-stage-end]","[p4-trace]"):
            continue
        r=fields(line)
        if tag=="[p41-stage]":
            stage=int(r["mode"]) if int(r["dual"]) else None
        elif tag=="[p41-stage-end]":
            stage=None
        elif tag=="[p41-queue]":
            role=int(r["worker"])
            require(role not in queues and r["graphics"]!=r["transfer"] and int(r["flags"])&7==4
                    and r["granularity"]=="1,1,1" and r["calibrated"]=="1", "invalid transfer queue")
            queues[role]=r
        elif tag=="[p41-image]":
            require(r["sharing"]=="concurrent" and r["layout"]=="general" and r["format"]=="rgba16f",
                    "invalid transfer image")
            images.add((int(r["worker"]),r["name"]))
        elif tag=="[p4-trace]" and stage is not None and int(r["worker"])==0:
            stages[int(r["trace_frame"])]=(stage,int(r["block"]))
        elif tag=="[p3-bridge]":
            n=int(r["trace_frame"])
            require(n==len(links)+1,"bridge trace gap")
            links[n]=r
        elif tag=="[p41-dma]":
            key=int(r["trace_frame"]),int(r["worker"])
            require(key not in events,"duplicate DMA evidence")
            events[key]=r
    require(set(queues)=={0,1} and queues[0]["pci"]!=queues[1]["pci"],"missing physical queue")
    require(images=={(i,name) for i in (0,1) for name in ("around","specular")},"missing images")
    require(links and len(events)==2*len(links),"incomplete DMA evidence")
    groups=defaultdict(list)
    for n,r in links.items():
        mode,block=stages.get(n,(initial,-1))
        for role in (0,1):
            event=events[n,role]
            queue=queues[role]
            async_copy=mode>role
            require(event["pci"]==queue["pci"] and event["family"]==queue["transfer" if async_copy else "graphics"]
                    and int(event["mode"])==mode and event["slot"]==r["worker_f" if role else "primary_f"]
                    and all(event[k]==r[k] for k in ("bytes","segments","game_frame")),f"DMA job {n} mismatch")
            stats=intersection(event)
            require(async_copy or not stats["overlap_us"], "serial transfer overlaps local dispatch")
            if not bench or block>0:
                groups[mode,role].append(stats)
    if bench:
        for mode in plan["env"]["SB4_P41_MODES"].split(","):
            for role in (0,1):
                require(len(groups[modes[mode],role])==int(plan["env"]["SB4_P4_DRAWS"])*3,"missing timed DMA records")
    summary={f"{list(modes)[mode]}-{'worker' if role else 'primary'}":summarize(rows)
             for (mode,role),rows in sorted(groups.items())}
    return dict(id=out.name,verified=True,trace_count=len(links),queues=queues,summary=summary,
                log_sha256=digest(out/"game.log"),live=prior)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    for name in parser.parse_args().ids:
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid run ID")
        folder=ROOT/"runs"/name
        result=check(folder)
        path=folder/"overlap.json"
        saved=json.dumps(result,indent=2,allow_nan=False)
        if path.exists():
            require(json.loads(path.read_text(encoding="utf-8"))==json.loads(saved),"archive differs")
        else:
            path.write_text(saved,encoding="utf-8")
        print(name,result["trace_count"],[(k,round(v["overlap_ms"]["mean"],4),round(v["fraction"],3))
                                       for k,v in result["summary"].items()])
