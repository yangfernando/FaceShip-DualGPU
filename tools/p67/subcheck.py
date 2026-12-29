"""Reconstruct physical bounce dispatches inside unchanged logical DMA packets.

python -B tools/p67/subcheck.py RUN_ID [RUN_ID ...]

Read-only. This supplements check.py's raw-image and clock validation.
"""
import argparse
from collections import Counter
import io
import json
from pathlib import Path
import re
import sys

RUNS = Path(__file__).resolve().parents[2]/"runs"
TARGETS = (1, 2, 4, 8, 16, 32)
TAGS = ("[p3-segment]", "[p3-dispatch]", "[p62-transfer]", "[p3-bridge]",
        "[p67-secondary]", "[p41-dma]")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def packets(lo, hi, logical):
    """Original logical ownership. Rounding happens before physical subdivision."""
    require(all(type(v) is int for v in (lo,hi,logical))
            and 0 <= lo < hi <= 65535 and logical in (1,min(4,hi-lo)),
            "invalid logical interval")
    edge = [lo+(hi-lo)*i//logical for i in range(logical+1)]
    return list(zip(edge,edge[1:]))


def bands(lo, hi, logical, target):
    """Return a list of half-open absolute row ranges in actual dispatch order."""
    require(type(target) is int and target in TARGETS, "invalid physical target")
    result = []
    for a,b in packets(lo,hi,logical):
        groups = (b-a+7)//8
        n = min(groups,(target+logical-1)//logical)
        edge = [a+8*(i*groups//n) for i in range(n)] + [b]
        result.extend(zip(edge,edge[1:]))
    return result


def geometry(lo, hi, logical, target):
    jobs = bands(lo,hi,logical,target)
    return dict(lo=lo, hi=hi, logical=logical, target=target, dispatches=len(jobs),
                bands=",".join(f"{a}-{b}" for a,b in jobs))


def fields(line):
    result = {}
    for token in line.split()[1:]:
        name,eq,value = token.partition("=")
        require(eq and name and value and name not in result, f"invalid log token {token}")
        result[name] = int(value) if value.isascii() and value.isdigit() else value
    return result


def match(row, **expected):
    for key,value in expected.items():
        require(row.get(key)==value and type(row[key]) is type(value),
                f"trace {row.get('trace_frame')} expected {key}={value}, got {row.get(key)}")


def check_burst(n, items, opts, totals, pending):
    """Cross-check a whole dual trace when both command streams have been recorded."""
    tags = [t for t,_ in items]
    required = ["[p67-secondary]","[p3-dispatch]","[p62-transfer]","[p3-bridge]",
                "[p67-secondary]","[p3-dispatch]"]
    require(tags[-6:]==required and tags[:-6]==["[p3-segment]"]*(len(items)-6),
            f"trace {n} incomplete or misordered packet/physical dispatch")
    secondary_w,worker,transfer,b,secondary_p,primary = [r for _,r in items[-6:]]
    game,width,h,split = (b[key] for key in ("game_frame","width","height","split"))
    require(0<split<h and game>0 and width>0, f"trace {n} invalid extent")
    flip = bool(opts.get("flip",False))
    top, bottom = (0,split), (split,h)
    p,w = (bottom,top) if flip else (top,bottom)
    count = min(4,w[1]-w[0])
    area = width*(w[1]-w[0])
    match(b,slot=(n-1)%3,width=opts["width"],segments=count,bytes=24*area,
          reverse=int(flip),rate=1,phase=0)
    require(len(items)==count+6, f"trace {n} changed original DMA segment count")
    for i,(lo,hi) in enumerate(packets(*w,count)):
        match(items[i][1],game_frame=game,slot=b["worker_f"],index=i,lo=lo,hi=hi)
    match(transfer,game_frame=game,slot=b["slot"],primary_f=b["primary_f"],worker_f=b["worker_f"],
          width=width,height=h,lo=w[0],hi=w[1],segments=count,planes=3,direct_bytes=8*area,
          bounce_bytes=16*area,bytes=24*area)
    cards = ("01:00.0","03:00.0")
    if opts.get("reverse"):
        cards = cards[::-1]
    audit = int(game in (opts.get("frames") or ()))
    for role,job,dispatch,span,logical,key in (
            (0,secondary_p,primary,p,1,"primary_f"),(1,secondary_w,worker,w,count,"worker_f")):
        slot = b[key]
        require(0<=slot<3, f"trace {n} invalid renderer slot")
        ident = dict(trace_frame=n,worker=role,game_frame=game,slot=slot)
        expected = geometry(*span,logical,opts["secondary"])
        match(job,**ident,**expected)
        require(job.keys()==(ident|expected).keys(),f"trace {n} unexpected secondary fields")
        match(dispatch,**ident,pci=cards[role],trace_width=width,trace_height=h,split_y=split,
              master_lo=p[0],master_hi=p[1],worker_lo=w[0],worker_hi=w[1],dispatches=logical,
              rate=1,phase=0,flip=int(flip),audit=audit,full=audit*(1-role))
        pending[n,role] = dict(**ident,pci=cards[role],segments=count,bytes=24*area)
        stats = totals[role]
        stats["logical"] += logical
        stats["dispatches"] += expected["dispatches"]
        stats["pixels"] += width*(span[1]-span[0])
        stats["histogram"][expected["dispatches"]] += 1
    return count,24*area


def verify(lines, opts):
    """Consume a complete live game.log string or iterator. Keep only unretired slots."""
    if isinstance(lines,str):
        lines = io.StringIO(lines)
    if not isinstance(opts,dict):
        opts = vars(opts)
    active = opts.get("dual",True) and opts.get("direct",True)
    if not active:
        require(not any(line.startswith("[p67-secondary]") for line in lines),
                "physical dispatch without dual direct lighting")
        return dict(enabled=False)
    require(type(opts.get("secondary")) is int and opts["secondary"] in TARGETS,
            "missing or invalid secondary target")
    totals = [dict(logical=0,dispatches=0,pixels=0,histogram=Counter()) for _ in range(2)]
    pending, items = {}, []
    traces = segments = transferred = 0
    for line in lines:
        if not line.startswith(TAGS):
            continue
        tag = line.partition(" ")[0]
        require(tag in TAGS,"malformed secondary evidence")
        row = fields(line)
        n = row["trace_frame"]
        if tag=="[p41-dma]":
            role = row["worker"]
            require((n,role) in pending,f"unpaired DMA query {n}/{role}")
            match(row,**pending.pop((n,role)))
            count = row["segments"]
            for label,size in (("bounce_ticks",count if role else 1),("copy_ticks",count)):
                ticks = str(row[label]).split(",")
                require(len(ticks)==2*size and all(t.isascii() and t.isdigit() for t in ticks),
                        f"trace {n} {label} must keep the original logical queries")
            continue
        require(n==traces+1 and len(items)<10, f"misordered secondary trace {n}")
        items.append((tag,row))
        if tag=="[p3-dispatch]" and row["worker"]==0:
            count,size = check_burst(n,items,opts,totals,pending)
            require(len(pending)<=32,"unretired DMA evidence")
            traces += 1
            segments += count
            transferred += size
            items.clear()
    require(traces and not items and not pending, "incomplete secondary or DMA trace")
    for stats in totals:
        stats["histogram"] = {str(k):v for k,v in sorted(stats["histogram"].items())}
    return dict(enabled=True,target=opts["secondary"],traces=traces,dma_segments=segments,
                bytes=transferred,primary=totals[0],worker=totals[1])


def evaluate(name):
    folder = (RUNS/name).resolve()
    require(folder.parent==RUNS.resolve() and folder.name==name and
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    plan,report = (json.loads((folder/file).read_text(encoding="utf-8-sig"))
                   for file in ("plan.json","report.json"))
    opts = plan["options"]
    require(opts["id"]==name and report["passed"] is True and report["requested"]==opts
            and plan["dual"] is True and report["dual"] is True and not report["fallback"]
            and opts["direct"] is True and opts["dual"] is True and opts["route"]!="play",
            "expected a successful dual direct scripted run")
    match(plan["env"],SB4_P67="1",SB4_P67_SECONDARY=str(opts["secondary"]))
    match(report["lighting"],secondary=opts["secondary"])
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as stream:
        result = verify(stream,opts)
    require(report["plans"]==(result["traces"] if opts["adaptive"] else 0),
            "secondary trace count differs")
    return result


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    try:
        for name in parser.parse_args().ids:
            print(name,json.dumps(evaluate(name),allow_nan=False))
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
