"""Recheck P6.3 live native DMA, GPU counters and selected image pairs offline."""

import argparse
import importlib.util
import json
import math
from pathlib import Path
import re
import statistics
import sys

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location("_p63_check_" + name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dependencies():
    # Older launch/check scripts import modules by short names. Bind these
    # only while importing their APIs, and never shadow tools/p63/check.py.
    old_path = sys.path.copy()
    names = ("build","run","audit","local_check","plan_check")
    previous = {name:sys.modules.get(name) for name in names}
    try:
        b = load("build", HERE/"build.py")
        sys.modules["build"] = b
        sys.path[:0] = [str(b.P62),str(b.P5),str(b.NEXT)]
        sys.modules["run"] = load("native", b.P5/"run.py")
        for name in ("audit","local_check","plan_check"):
            sys.modules[name] = load(name,b.P62/(name+".py"))
        legacy = load("legacy",b.P62/"check.py")
        audit = load("audit_check",b.P62/"audit_check.py")
        counters = load("direct_counts",b.P62/"direct_counts.py")
        return b, legacy, audit, counters
    finally:
        sys.path[:] = old_path
        for name,prior in previous.items():
            if prior is None:
                sys.modules.pop(name,None)
            else:
                sys.modules[name] = prior


build, legacy, audit, counters = dependencies()
ROOT = build.ROOT
require = legacy.require
match = audit.match


def clock_pairs(text, n, zero, bits):
    raw = [int(x) for x in text.split(",")]
    modulus = 1 << bits
    require(len(raw)==2*n and all(0<=v<modulus for v in raw), "invalid DMA timestamps")
    # Unwrap around this draw's graphics timestamp, using only the valid
    # low bits common to this GPU's graphics and transfer queue families.
    ticks = [(v-zero) % modulus for v in raw]
    require(ticks == sorted(ticks), "reversed timestamps on a single queue")
    return list(zip(ticks[::2],ticks[1::2]))


def duration(row, field, computed):
    reported = float(row[field])
    require(math.isfinite(reported) and 0 <= reported < 1e7 and abs(computed-reported)<=0.00001,
            f"trace {row['trace_frame']} invalid {field}")


def sample(dma, early, timing, bridge, queue, role, mode):
    """Validate a single endpoint in its own clock domain. Times are microseconds."""
    serial,game = bridge["trace_frame"],bridge["game_frame"]
    segments, width, split, height = (bridge[k] for k in ("segments","width","split","height"))
    lo, hi = (0,split) if bridge["reverse"] else (split,height)
    pixels = width*(hi-lo)
    require(0<=lo<hi<=height and width>0 and segments==min(hi-lo,4), "invalid segment geometry")
    slot = bridge["worker_f"] if role else bridge["primary_f"]
    family = queue["transfer"] if mode>role else queue["graphics"]
    tag = dict(trace_frame=serial,game_frame=game,worker=role,pci=queue["pci"],slot=slot)
    match(dma,**tag,mode=mode,family=family,bytes=bridge["bytes"],segments=segments)
    match(timing,**tag,bits=queue["graphics_bits"])
    bits,period = dma["bits"],float(dma["period_ns"])
    require(type(bits) is int and bits==min(queue["graphics_bits"],queue["transfer_bits"])
            and 36<=bits<=64 and 0<period<=1e6 and period==float(timing["period_ns"]),"DMA clock drift")
    scale = period/1000
    origin = timing["tick0"]
    stop = (timing["tick2"]-origin) % (1 << bits)
    work = clock_pairs(dma["bounce_ticks"],segments if role else 1,origin,bits)
    copies = clock_pairs(dma["copy_ticks"],segments,origin,bits)
    require(0<stop*scale<1e7 and max(work[-1][1],copies[-1][1])<=stop,
            f"trace {serial} timestamps outside graphics join")
    if role:
        require(all(c>=b for (_,b),(c,_) in zip(work,copies)),"worker exported unfinished bounce")

    def length(spans):
        return sum(b-a for a,b in spans)*scale

    def overlap(spans):
        return sum(max(0,min(b,y)-max(a,x)) for a,b in work for x,y in spans)*scale

    bounce_us,copy_us,overlap_us = length(work),length(copies),overlap(copies)
    require(bounce_us>0 and copy_us>0 and (mode>role or overlap_us==0), "invalid graphics/copy work")
    for key,value in (("bounce_us",bounce_us),("copy_us",copy_us),("overlap_us",overlap_us)):
        duration(dma,key,value)
    direct_us = direct_overlap = 0.0
    ahead = False
    if early is not None:
        require(mode==2 and family==1, "early transfer must use both dedicated queues")
        match(early,**tag,family=family,lo=lo,hi=hi,segments=segments,
              direct_bytes=pixels*8,bounce_bytes=pixels*16,bytes=pixels*24)
        match(bridge,bytes=pixels*24)
        direct = clock_pairs(early["direct_ticks"],1,origin,bits)
        require(direct[0][0]<direct[0][1]<=copies[0][0],"direct copy did not precede bounce packets")
        direct_us,direct_overlap = length(direct),overlap(direct)
        ahead = direct[0][0] < work[0][0]
        for key,value in (("direct_us",direct_us),("direct_overlap_us",direct_overlap),
                          ("total_copy_us",direct_us+copy_us),("total_overlap_us",direct_overlap+overlap_us)):
            duration(early,key,value)
    total = copy_us+direct_us
    shared = overlap_us+direct_overlap
    require(shared<=min(bounce_us,total)+1e-6,"double-counted overlap")
    return dict(bounce_us=bounce_us,packet_copy_us=copy_us,direct_us=direct_us,
                direct_overlap_us=direct_overlap,total_copy_us=total,total_overlap_us=shared,
                direct_started_before_bounce=ahead)


def distribution(values):
    data = sorted(values)
    return dict(mean=statistics.fmean(data),p50=statistics.median(data),p95=data[(95*len(data)-1)//100])


def verify_dma(text,opts,summary):
    active = opts["early"]
    mode = ("serial","primary","both").index(opts["transfer"])
    require(not active or (mode==2 and opts["direct"] and opts["rate"]==1 and opts["local_worker"]),
            "unexpected early-transfer configuration")
    queues = audit.records(text,"p41-queue",("worker",))
    require(set(queues)=={(0,),(1,)},"missing or duplicate queue families")
    devices = audit.DEVICES[::-1] if opts["reverse"] else audit.DEVICES
    for role, (pci,_) in enumerate(devices):
        q = queues[role,]
        match(q,pci=pci,graphics=0,transfer=1,calibrated=1,granularity="1,1,1",queue_index=0,requested=mode)
        require(q["flags"]&7==4 and all(36<=q[k]<=64 for k in ("graphics_bits","transfer_bits")),
                "invalid dedicated transfer family")
    keys = ("trace_frame","worker")
    bridge = audit.records(text,"p3-bridge")
    dma = audit.records(text,"p41-dma",keys)
    early = audit.records(text,"p63-early",keys)
    timing = audit.records(text,"p3-timing",keys)
    wanted = {(n,role) for n, in bridge for role in (0,1)}
    require(len(bridge)==summary["traces"] and len(bridge)>0 and set(dma)==set(timing)==wanted,
            "incomplete DMA evidence")
    require(set(early)==(wanted if active else set()),"missing or unexpected early packet")
    result = {"early":active,"traces":len(bridge),"bytes":sum(r["bytes"] for r in bridge.values()),
              "extra_direct_packets":len(bridge) if active else 0}
    require(result["bytes"]==summary["bytes"],"transfer total differs from P6.2 ownership log")
    for role,name in enumerate(("primary","worker")):
        rows = [sample(dma[n,role],early.get((n,role)),timing[n,role],row,queues[role,],role,mode)
                for (n,),row in bridge.items()]
        result[name] = {key:distribution(r[key] for r in rows) for key in rows[0] if key.endswith("_us")}
        result[name]["direct_started_before_bounce"] = sum(r["direct_started_before_bounce"] for r in rows)
        result[name]["overlap_fraction"] = sum(r["total_overlap_us"] for r in rows)/sum(r["total_copy_us"] for r in rows)
    if active:
        result["direct_bytes"] = sum(row["direct_bytes"] for (n,role),row in early.items() if not role)
        result["bounce_bytes"] = result["bytes"]-result["direct_bytes"]
        require(result["bounce_bytes"]==result["direct_bytes"]*2,"expected 8 + 16 bytes per worker pixel")
    return result


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    plan,report = (audit.read(folder/file) for file in ("plan.json","report.json"))
    opts,env = plan["options"],plan["env"]
    require(opts["id"]==name and report["requested"]==opts and opts["dual"] is True
            and report["passed"] is True and report["dual"] is True and plan["dual"] is True,
            "launch ID, effective device mode or requested options differ")
    require(opts["route"]!="play" and opts["upscale"]=="off" and opts["fg"]==0 and
            type(opts["early"]) is bool and not opts.get("fail_probe") and not opts.get("stale"),
            "only native scripted runs without injections are eligible")
    require(all((env.get(key)=="1")==opts[option] for key,option in (
                ("SB4_P63","early"),("SB4_P62","direct"),("SB4_ADAPTIVE","adaptive"),
                ("SB4_LOCAL_WORKER","local_worker"),("SB4_P3_FLIP","flip"),("SB4_P3_REVERSE","reverse")))
            and env["SB4_P3"]==env["SB4_P2_MIRROR"]=="1"
            and env["SB4_PT_PATHS"]==str(opts["paths"]) and env["SB4_P4_BOUNCES"]==str(opts["bounces"])
            and env["SB4_PT_RATE"]==str(opts["rate"]) and env["SB4_P5_FG"]=="0"
            and env["SB4_P41_MODE"]==opts["transfer"] and env["SB4_P2_SPLIT"]==str(opts["split"])
            and env.get("SB4_P2_FRAMES","")==",".join(map(str,sorted(set(opts["frames"] or ())))),
            "launch mode, split or selected frames differ")
    require(report.get("direct") is opts["direct"] and report.get("early") is opts["early"]
            and plan["build"]["commit"]==build.COMMIT and plan["build"]["stable_emitters"] is True,
            "unexpected launch or build")
    text = (folder/"game.log").read_text(encoding="utf-8",errors="replace")
    require(not any(s in text for s in ("[p63-error]", "[p62-error]", "[p41-error]", "[p4-error]",
            "[local-error]", "panicked at", "[p5-fg-error]")), "GPU or runtime failure")
    # Reuse the established per-draw sequence, live clocks, physical device,
    # P6.2 plane sizes, adaptive controller and local worker checks.
    base = legacy.evaluate(name)
    transport = verify_dma(text,opts,base["summary"])
    require(report["early_samples"]==2*transport["extra_direct_packets"],"reported DMA count mismatch")
    images,work = [],[]
    if opts["frames"] and opts["direct"]:
        proof = audit.evaluate(name)
        require(proof["passed"] and proof["summary"]["bytes"]==transport["bytes"]
                and proof["log_sha256"]==base["log_sha256"],"invalid P6.2 readbacks")
        images = proof["samples"]
        work = counters.verify(folder)
        require({(s["trace_frame"],s["game_frame"],s["hits"],s["remote_hits"]) for s in work}==
                {(s["meta"]["trace_frame"],s["meta"]["game_frame"],s["hits"],s["worker_hits"]) for s in images},
                "readback and independently reconstructed hit counts differ")
    return dict(schema="faceship.p63.live.v1",**{**base,"samples":images or base["samples"]},
                dma=transport,work=work,plan_sha256=build.digest(folder/"plan.json"),
                report_sha256=build.digest(folder/"report.json"),timing_only=not (opts["frames"] or opts["images"]))


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--check",action="store_true",help="verify without writing an archive")
    args = parser.parse_args(argv)
    for name in args.ids:
        result = evaluate(name)
        path = ROOT/"runs"/name/"p63-check.json"
        data = json.dumps(result,allow_nan=False,indent=2)
        if path.exists():
            require(audit.read(path)==json.loads(data),"saved result differs")
        elif not args.check:
            with path.open("x",encoding="utf-8") as file:
                file.write(data+"\n")
        d = result["dma"]
        print(name, "early",d["early"],"traces",d["traces"],"bytes",d["bytes"],
              "image samples",len(result["samples"]),"GPU overlap fractions",
              *(round(d[role]["overlap_fraction"],4) for role in ("primary","worker")))


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
