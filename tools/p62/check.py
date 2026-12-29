"""Verify adaptive row plans, per-device work and live merged images, without launching a game."""
import argparse
import json
import re
import struct
import sys
from types import SimpleNamespace

from build import ROOT, P2, COMMIT, digest
import run
import local_check
from plan_check import require, verify

sys.path.insert(0,str(ROOT/"build/p2/python"))
raw=run.module("p2check",P2/"check.py")



p4 = run.module("p4check", ROOT/"tools/p4next/check.py")

def check_transfers(text, rows, opts):
    entries=[line for line in text.splitlines() if line.startswith("[p62-transfer] ")]
    if not opts["direct"]:
        require(not entries, "unexpected direct transfer")
        return
    require(len(entries)==len(rows), "missing direct transfer")
    for line,r in zip(entries,rows):
        f={k:int(v) for k,v in (s.split("=") for s in line.split()[1:])}
        w,h,split=r["trace_width"],r["trace_height"],r["split_y"]
        lo,hi=(0,split) if opts["flip"] else (split,h)
        pixels=(hi-lo)*w
        expected=dict(trace_frame=r["trace_frame"],game_frame=r["game_frame"],slot=r["slot"],
                      worker_f=r["worker_slot"],primary_f=r["primary_slot"],lo=lo,hi=hi,width=w,height=h,
                      segments=r["segments"],planes=3,direct_bytes=pixels*8,bounce_bytes=pixels*16,bytes=pixels*24)
        require(f==expected and f["bytes"]==r["bytes"],f"wrong transport at trace {r['trace_frame']}")


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid ID")
    out=ROOT/"runs"/name
    plan,report=[raw.load(out/k) for k in ("plan.json","report.json")]
    opts=plan["options"]
    require(report["passed"] and report["dual"] and not report["fallback"] and plan["dual"]
            and plan["build"]["commit"]==COMMIT and plan["exe_sha256"]==plan["build"]["exe"], "wrong build or launch")
    text=(out/"game.log").read_text(encoding="utf-8",errors="replace")
    run.baseline.verify_stop(report["exit_code"],text)
    sizes=set(map(int, re.findall(r"^\[p4-local\] .*?\bwidth=(\d+)",text,re.M)))
    require(len(sizes)==1, "fixed-window check requires one internal size")
    width,=sizes
    actual=report["actual"]
    replay=run.baseline.trace_report(text)
    replay.update(dual=True)
    run.verify_runtime(text,SimpleNamespace(**opts),replay)
    for k in ("traced","presented","logic_updates","interpolated","dlss_traced","dlss_calls","fg_reported"):
        require(actual[k]==replay["actual"][k],f"changed runtime evidence {k}")
    output=opts["width"]
    if opts["upscale"]=="off":
        require(width==output,"wrong native width")
    else:
        dims=actual["dimensions"]
        require(len(dims)==1 and dims[0][0]==width, "DLSS input vs trace size")
        output=dims[0][2]
        require(0<width<=output, "invalid upscaler input")
    opts=dict(opts,width=width)
    require(run.check_budget(text,SimpleNamespace(**opts),True)==report["budget"],"budget mismatch")
    cards=list(raw.CARDS.values())
    if opts["reverse"]:
        cards.reverse()
    for role,(pci,uid) in enumerate(cards):
        require(f"[p2-device] worker={str(bool(role)).lower()} pci={pci} uuid={uid} " in text
                and f"reason=normal role={('primary','worker')[role]} pci={pci} drained=true" in text,"GPU identity or shutdown")
    plans,schedule=p4.plans_for(text,opts)
    summary,rows=verify(text,opts,plans)
    if opts["adaptive"]:
        require(len(plans)==len(rows),"plan count")
        for i,r in enumerate(rows,1):
            require(all(int(plans[i][k])==r[v] for k,v in (("game_frame","game_frame"),("width","trace_width"),
                        ("height","trace_height"),("split_y","split_y"))),"plan differs from live transfer")
    check_transfers(text,rows,opts)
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
    return dict(passed=True,id=name,internal_width=width,output=output,exe=plan["exe_sha256"],summary=summary,schedule=schedule,local=local,
                samples=samples,log_sha256=digest(out/"game.log"))


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("ids",nargs="+")
    for name in p.parse_args().ids:
        result=evaluate(name)
        path=ROOT/"runs"/name/"bridge-check.json"
        data=json.dumps(result,allow_nan=False,indent=2)
        if path.exists():
            require(raw.load(path)==json.loads(data),"saved result differs")
        else:
            path.write_text(data,encoding="utf-8")
        print(name,result["summary"],result["schedule"],"worker fraction",result["local"]["primary_fraction"])
