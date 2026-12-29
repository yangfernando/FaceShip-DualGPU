"""Verify adaptive row plans, per-device work and live merged images, without launching a game."""
import argparse
import json
import re
import struct
import sys
from types import SimpleNamespace

from build import ROOT, P2, P41, COMMIT, digest
import run
import local_check
from plan_check import require, verify

sys.path.insert(0,str(ROOT/"build/p2/python"))
raw=run.module("p2check",P2/"check.py")
dma=run.module("p41dma",P41/"overlap.py")


def plans_for(text, opts):
    plans, times, used = {}, set(), set()
    resets = changes = 0
    percent = base = opts["split"]
    epoch = last_change = 0
    for line in text.splitlines():
        if not line.startswith(("[p44-plan] ","[p41-dma] ","[p3-timing] ")):
            continue
        f=dma.fields(line)
        serial=int(f["trace_frame"])
        if not line.startswith("[p44-plan] "):
            times.add((serial,int(f["worker"]),line.startswith("[p41-dma]")))
            continue
        require(opts["adaptive"] and serial==len(plans)+1, "unexpected plan / gap")
        n=int(f["percent"])
        feedback=int(f["feedback"])
        require(int(f["base"])==base and min(20,base)<=n<=max(80,base),"invalid cut")
        require(int(f["paths"])==opts["paths"] and int(f["bounces"])==opts["bounces"]
                and int(f["rate"])==opts["rate"] and int(f["flip"])==int(opts["flip"]),"plan budget")
        if int(f["reset"]):
            resets+=1
            epoch+=1
            last_change=serial
            require(n==base and feedback==0,"reset used stale feedback")
        elif n!=percent:
            require(0<abs(n-percent)<=2 and serial-last_change>=4 and feedback,"unbounded adjustment")
            changes+=1
            last_change=serial
        require(int(f["epoch"])==epoch and epoch>0,"invalid generation")
        if feedback:
            require(1<=serial-feedback<=12 and feedback not in used
                    and int(plans[feedback]["epoch"])==epoch
                    and int(plans[feedback]["game_frame"]) not in (opts["frames"] or [])
                    and all((feedback,w,t) in times for w in (0,1) for t in (False,True)),
                    "unretired, old, audited or reused timing")
            used.add(feedback)
        plans[serial]=f
        percent=n
    percents=[int(p["percent"]) for p in plans.values()] or [base]
    return plans,dict(changes=changes,resets=resets,feedback=len(used),min=min(percents),max=max(percents),last=percent)


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid ID")
    out=ROOT/"runs"/name
    plan,report=[raw.load(out/k) for k in ("plan.json","report.json")]
    opts=plan["options"]
    require(report["passed"] and report["dual"] and not report["fallback"] and plan["dual"]
            and plan["build"]["commit"]==COMMIT and plan["exe_sha256"]==plan["build"]["exe"], "wrong build or launch")
    text=(out/"game.log").read_text(encoding="utf-8",errors="replace")
    run.baseline.verify_stop(report["exit_code"],text)
    run.baseline.verify_renderer(run.baseline.trace_report(text),opts["width"])
    require(run.check_budget(text,SimpleNamespace(**opts),True)==report["budget"],"budget mismatch")
    cards=list(raw.CARDS.values())
    if opts["reverse"]:
        cards.reverse()
    for role,(pci,uid) in enumerate(cards):
        require(f"[p2-device] worker={str(bool(role)).lower()} pci={pci} uuid={uid} " in text
                and f"reason=normal role={('primary','worker')[role]} pci={pci} drained=true" in text,"GPU identity or shutdown")
    plans,schedule=plans_for(text,opts)
    summary,rows=verify(text,opts,plans)
    if opts["adaptive"]:
        require(len(plans)==len(rows),"plan count")
        for i,r in enumerate(rows,1):
            require(all(int(plans[i][k])==r[v] for k,v in (("game_frame","game_frame"),("width","trace_width"),
                        ("height","trace_height"),("split_y","split_y"))),"plan differs from live transfer")
    local=local_check.verify(text,opts)
    require(local["enabled"]==opts["local_worker"],"worker mode")
    readbacks={r["trace_frame"]:r for r in rows if r["audit"]}
    samples=[]
    for path in sorted((out/"p2").glob("*.json")):
        m=raw.load(path)
        f=readbacks.pop(m["trace_frame"])
        w,h=m["trace_width"],m["trace_height"]
        require(m["role"]=="primary" and (m["pci"],m["uuid"])==cards[0] and m["slot"]==f["primary_slot"] and
                all(m[k]==f[k] for k in ("resources","phase","split_y","game_frame","trace_width","trace_height")),"stale capture")
        words=struct.unpack("<32I",path.with_suffix(".constants.bin").read_bytes())
        require([words[i] for i in (10,11,12,13,23,25,26)]==
                [opts["width"],m["rows"],m["trace_frame"],opts["bounces"],opts["paths"],opts["rate"],m["phase"]],
                "GPU push budget")
        diff={}
        for plane in raw.PLANES:
            pair=[path.with_suffix(f".{kind}_{plane}.bin") for kind in ("full","split")]
            require(all(p.stat().st_size==w*h*8 for p in pair),"truncated capture")
            diff[plane]=raw.compare_images(*pair,w,h,m["split_y"])
        require(m["full_split_equal"] and all(v["changed"]==0 for v in diff.values()),f"image mismatch {path} {diff}")
        samples.append(dict(meta=m,images=diff))
    require(not readbacks,"missing samples")
    return dict(passed=True,id=name,exe=plan["exe_sha256"],summary=summary,schedule=schedule,local=local,
                samples=samples,log_sha256=digest(out/"game.log"))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("ids",nargs="+")
    for name in p.parse_args().ids:
        result=evaluate(name)
        path=ROOT/"runs"/name/"next-check.json"
        data=json.dumps(result,allow_nan=False,indent=2)
        if path.exists():
            require(raw.load(path)==json.loads(data),"saved result differs")
        else:
            path.write_text(data,encoding="utf-8")
        print(name,result["summary"],result["schedule"],"worker fraction",result["local"]["primary_fraction"])
