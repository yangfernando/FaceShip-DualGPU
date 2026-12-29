"""Re-evaluate P3 process, launch, transport, dispatch, device and raw-image evidence."""
import argparse
import json
import re
import sys

from build import ROOT, P2, COMMIT, digest
from dispatch_check import verify, require
from run import module, transport, baseline

sys.path.insert(0,str(ROOT/"build/p2/python"))
raw = module("p2check", P2 / "check.py")
lights = module("lights", P2 / "split_emitters.py")


def evaluate(out):
    plan, result = [raw.load(out/k) for k in ("plan.json","report.json")]
    opts, env = plan["options"],plan["env"]
    text = (out/"game.log").read_text(encoding="utf-8", errors="replace")
    dual = plan["dual"]
    require(plan["build"]["commit"] == COMMIT and plan["exe_sha256"] == plan["build"]["exe"], "build mismatch")
    require(result["passed"] and dual == result["dual"] and result["fallback"] == plan["fallback"],"failed launch")
    require(env.get("SB4_P3","0")==str(int(dual)) and env["SB4_P2_SPLIT"] == str(opts["split"])
            and env["SB4_PT_RATE"]==str(opts["rate"]) and env["SB4_PT_PATHS"]==str(opts["paths"])
            and env.get("SB4_P2_FRAMES","")==",".join(map(str,sorted(set(opts["frames"] or ())))),
            "launch options inconsistent")
    require(not opts["require_dual"] or dual, "strict fallback")
    require(not any(mark in text for mark in ("[crash]", "[p3-error]", "[p2-error]", "[p3-inject]")),
            "fault or interrupted log")
    baseline.verify_stop(result["exit_code"],text)
    baseline.verify_renderer(baseline.trace_report(text),opts["width"])
    if opts["route"]!="title":
        warp=baseline.warp_report(text, result["warp"]["requested"])
        require(warp==result["warp"] and warp["issued"] and warp["selected"], "warp not confirmed")
    devices = re.findall(r"^\[p2-device\] worker=(true|false) pci=(\S+) uuid=(\w+) luid=(\w+) family=\d+ mirror=(true|false)$",text,re.M)
    cards = dict(raw.CARDS)
    if dual and opts["reverse"]:
        cards["primary"], cards["worker"] = cards["worker"], cards["primary"]
    require(len(devices)==(2 if dual else 1) and len({d[3] for d in devices})==len(devices), "alias or device count")
    require({(d[0],d[1],d[2],d[4]) for d in devices}==
            {(str(r=="worker").lower(),*cards[r],str(dual).lower()) for r in (cards if dual else ["primary"])},
            "device mismatch")
    audit = {}
    if dual:
        require(not plan["fallback"] and "[p3-ready]" in text and "worker_surface=false worker_swapchain=false" in text,
                "missing device pair")
        for role,(pci,_) in cards.items():
            require(text.count(f"[p3-detach] reason=normal role={role} pci={pci} drained=true")==1,
                    f"missing normal detach on {role}")
        require(env.get("SB4_P3_REVERSE","0")==str(int(opts["reverse"])) and
                env.get("SB4_P3_FLIP","0")==str(int(opts["flip"])), "role mismatch")
        table=transport.inventory(transport.read_result(out,"devices",["--list"]),True)
        case=dict(src=cards["worker"][0],dst=cards["primary"][0],width=opts["width"],
                  height=opts["width"]*9//16,rate=opts["rate"],frames=5,warmup=1,mode="import",
                  segments=4,delay_ms=0,verify=True)
        checked=transport.validate(transport.read_result(out,"probe",transport.cli(case)),case,table)
        require(checked==result["probe"]["verify"] and all(table[p]==uid for p,uid in cards.values()),"probe mismatch")
        summary, rows = verify(text, opts)
        completed = re.findall(r"^\[p2-mirror\] complete draws=(\d+) traces=(\d+)$",text,re.M)
        require(len(completed)==1 and int(completed[0][1])==summary["traces"],"incomplete trace count")
        if result["mode"]=="timing":
            require(int(completed[0][0])==result["window"]["frame_log_rows"],"missing draws")
        audit={row["trace_frame"]:row["game_frame"] for row in rows if row["audit"]}
        resources = {int(i):int(v) for i,v in re.findall(
            r"^\[p3-bridge\] trace_frame=(\d+) .*? resources=(\d+) ", text, re.M)}
    else:
        require("[p3-bridge]" not in text and "[p3-ready]" not in text and "worker=true" not in text,"unexpected worker")
        timed = raw.timers(text,opts)
        require(bool(timed)==bool(opts["split"]), "single mode split mismatch")
        if timed:
            require(sorted(i for _,i in timed)==list(range(1,len(timed)+1)), "single timer gap")
        audit={i:row[0] for (_,i),row in timed.items() if row[1]}
        summary=dict(single=True,split=opts["split"],traces=len(timed) if timed else None)
    if opts["images"]:
        expected = {f"frame-{n:06d}.png" for n in range(3240,4321,180)}
        actual={p.name:digest(p) for p in (out/"images").glob("*.png")}
        require(actual==result["image_sha256"] and set(actual)==expected, "missing or altered PNGs")
    samples=[]
    original=raw.CARDS
    try:
        raw.CARDS=cards
        for path in sorted((out/"p2").glob("*.json")):
            sample,_=raw.sample(path,opts)
            m=sample["meta"]
            require(m["role"]=="primary" and audit.pop(m["trace_frame"],None)==m["game_frame"],"unmatched capture")
            if dual:
                row=rows[m["trace_frame"]-1]
                require(resources[m["trace_frame"]]==m["resources"] and
                        row["primary_slot"]==m["slot"] and
                        all(row[k]==m[k] for k in ("trace_width","trace_height","split_y","phase")),
                        "readback belongs to another submission")
            samples.append(sample)
    finally:
        raw.CARDS=original
    require(not audit and {s["meta"]["game_frame"] for s in samples}==set(opts["frames"] or ()), "incomplete sample set")
    passed=all(s["meta"]["full_split_equal"] and all(not d["changed"] for d in s["partition"].values())
               for s in samples)
    report=dict(passed=passed,dual=dual,fallback=result["fallback"],exe_sha256=plan["exe_sha256"],
                summary=summary,readbacks=samples,lights=lights.review(out) if samples else {},
                digests={k:digest(out/k) for k in ("game.log","plan.json","report.json","frames.csv") if (out/k).exists()})
    return json.loads(json.dumps(report,allow_nan=False))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    ok=True
    for rid in parser.parse_args().ids:
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",rid),"invalid id")
        folder=ROOT/"runs"/rid
        report=evaluate(folder)
        dest=folder/"p3-check.json"
        if dest.exists():
            require(raw.load(dest)==report, "stored audit differs")
        else:
            baseline.save(dest,report)
        print(rid,report["passed"],report["summary"],flush=True)
        ok &= report["passed"]
    return 0 if ok else 1


if __name__=="__main__":
    sys.exit(main())
