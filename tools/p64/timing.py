"""Offline live-route diagnostics. Never submit GPU work or patch renderer sources.

The primary transfer and compute queues share one calibrated clock. Positive
gap_us means the last import ended after the local bounce. The worker's
timestamps and host waits describe separate timelines and are never added to it.
Use check.py for the full control-law replay and image acceptance.
"""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median


def require(ok, message):
    if not ok:
        raise ValueError(message)


def difference(a, b, bits, period):
    """Signed microseconds within half the hardware timestamp range."""
    require(36 <= bits <= 64 and 0 < period <= 1e6, "invalid GPU clock")
    half = 1 << (bits - 1)
    require(0 <= a < 2*half and 0 <= b < 2*half, "tick outside clock domain")
    return ((a-b+half) % (2*half) - half) * period / 1000


def fields(line):
    row = {}
    for token in line.split()[1:]:
        name, sep, value = token.partition("=")
        require(sep and name not in row and value, "bad log field " + token)
        if value.lstrip("-").isdigit():
            value = int(value)
        elif name.endswith("_us") or name == "period_ns":
            value = float(value)
            require(math.isfinite(value), "invalid time " + token)
        row[name] = value
    return row


def parse(text):
    keep = {"[p3-bridge]", "[p3-timing]", "[p41-dma]", "[p41-queue]", "[p4-local]",
            "[p62-work]", "[p63-early]", "[p44-plan]", "[p64-plan]"}
    frames, queues = {}, {}
    complete = None
    for line in text.splitlines():
        if line.startswith("[p2-mirror] complete "):
            complete = int(line.rsplit("traces=", 1)[1])
        tag = line.partition(" ")[0]
        if tag not in keep:
            continue
        r = fields(line)
        role = r.get("worker")
        if tag == "[p41-queue]":
            require(role not in queues and r["calibrated"] == 1, "missing calibrated queue")
            queues[role] = r
            continue
        n = r["trace_frame"]
        row = frames.setdefault(n, {})
        key = tag[1:-1] + ("" if role is None else str(role))
        require(key not in row, f"duplicate {key} for trace {n}")
        row[key] = r
    require(set(queues) == {0, 1} and complete and len(frames) == complete
            and set(frames) == set(range(1, complete+1)), "incomplete live trace log")
    return frames, queues


def endpoint(frame, queue, role):
    tag = str(role)
    b = frame["p3-bridge"]
    t, d, e = (frame[k+tag] for k in ("p3-timing", "p41-dma", "p63-early"))
    slot = b["worker_f" if role else "primary_f"]
    bits, period = d["bits"], d["period_ns"]
    require(bits == min(queue["graphics_bits"], queue["transfer_bits"])
            and period == t["period_ns"] and d["family"] == e["family"] == queue["transfer"]
            and all(r["slot"] == slot and r["pci"] == queue["pci"] for r in (d,t,e))
            and d["bytes"] == e["bytes"] == b["bytes"] and d["mode"] == 2, "wrong clock or slot")
    stop = difference(t["tick2"], t["tick0"], t["bits"], period)
    local = difference(t["tick1"], t["tick0"], t["bits"], period)
    require(0 < local <= stop < 1e7 and abs(local-t["local_us"]) <= 1e-5
            and abs(stop-local-t["tail_us"]) <= 1e-5, "invalid local span")
    origin = t["tick0"] % (1 << bits)
    def offsets(value, count):
        ticks = [difference(int(v), origin, bits, period) for v in value.split(",")]
        require(len(ticks) == count*2 and 0 <= ticks[0] <= ticks[-1] <= stop
                and ticks == sorted(ticks), "time outside GPU join")
        return ticks
    bounce = offsets(d["bounce_ticks"], b["segments"] if role else 1)
    transfers = offsets(str(e["direct_ticks"])+","+str(d["copy_ticks"]), b["segments"]+1)
    require(bounce[-1] <= local and (not role or all(
        b1 <= c0 for b1,c0 in zip(bounce[1::2],transfers[2::2]))), "invalid dispatch and transfer order")
    return dict(local=local, tail=stop-local, gap=transfers[-1]-bounce[-1], span=stop,
                join=stop-max(transfers[-1],bounce[-1]))


def samples(text, opts):
    require(opts["early"] and opts["direct"] and opts["rate"] == 1 and not opts["fg"]
            and opts["upscale"] == "off" and opts["transfer"] == "both", "need native early DMA")
    frames, queues = parse(text)
    adaptive = opts["adaptive"]
    modern = adaptive and not opts.get("legacy", True)
    history = {}
    for n in range(1,len(frames)+1):
        frame = frames[n]
        b = frame["p3-bridge"]
        game, width, height, split = (b[k] for k in ("game_frame","width","height","split"))
        require(all(r["game_frame"] == game for r in frame.values()), f"mixed frames at {n}")
        plan = frame.get("p44-plan")
        ctrl = frame.get("p64-plan")
        require(bool(plan) == adaptive and bool(ctrl) == modern, f"wrong control mode at {n}")
        percent = plan["percent"] if plan else opts["split"]
        cut = min(height-1, max(1,height*percent//100))
        require(width == opts["width"] and split == cut and b["paths"] == opts["paths"]
                and b["bounces"] == opts["bounces"] and b["reverse"] == int(opts["flip"])
                and b["rate"] == 1 and b["phase"] == 0, f"workload drift at {n}")
        lo, hi = (0,split) if b["reverse"] else (split,height)
        total, remote = width*height, width*(hi-lo)
        audit = int(game in (opts.get("frames") or ()))
        for role in (0,1):
            work = frame["p62-work"+str(role)]
            span = (lo,hi) if role else ((hi,height) if lo == 0 else (0,lo))
            require((work["lo"],work["hi"]) == span and work["direct_pixels"] ==
                    (remote if role else total-remote) and work["transferred"] == remote
                    and work["bytes"] == b["bytes"] == remote*24 and work["audit"] == audit
                    and frame["p3-timing"+str(role)]["audit"] == audit, f"bad ownership at {n}")
        worker = frame["p4-local1"]
        require(worker["dense"] == worker["exports"] == remote and worker["enabled"] == 1
                and worker["primary"] == remote + worker["sparse"], "wrong local count")
        p, w = (endpoint(frame, queues[role], role) for role in (0,1))
        reset, epoch, feedback = (plan[k] for k in ("reset","epoch","feedback")) if plan else (0,0,0)
        prior = history.get(feedback)
        require(not feedback or (not reset and prior and not prior["audit"] and prior["epoch"] == epoch
                and 0 < n-feedback <= 12), f"stale feedback for {n}")
        if ctrl:
            guard = max(0,prior["worker_span_us"]-prior["primary_local_us"]) if prior else 0
            require(all(ctrl[k] == plan[k] for k in ("reset","epoch","percent","split_y","feedback"))
                    and ctrl["source_percent"] == (prior["percent"] if prior else 0)
                    and abs(ctrl["guard_us"]-guard) <= 1e-5
                    and abs(ctrl["gap_us"]-(prior["gap_us"] if prior else 0)) <= 1e-5,
                    f"feedback differs from actual GPU clocks at {n}")
        if prior and not modern:
            prior["legacy_worker_minus_primary_us"] = plan["worker_us"] - plan["primary_us"]
        history[n] = dict(trace_frame=n, game_frame=game, audit=audit, epoch=epoch, feedback=feedback,
                          reset=reset, percent=percent, width=width, height=height, paths=b["paths"],
                          bounces=b["bounces"], resources=b["resources"], primary_pixels=total-remote,
                          worker_pixels=remote, worker_sparse=worker["sparse"], bytes=b["bytes"],
                          gap_us=p["gap"], primary_span_us=p["span"], primary_local_us=p["local"],
                          primary_tail_us=p["tail"], worker_span_us=w["span"], host_wait_us=b["host_wait_us"],
                          join_after_last_us=p["join"],
                          tick2=frame["p3-timing0"]["tick2"], period_ns=frame["p3-timing0"]["period_ns"])
    return list(history.values())


def distribution(values):
    seq = sorted(values)
    return dict(n=len(seq), min=round(seq[0],3), median=round(median(seq),3),
                p95=round(seq[(95*len(seq)-1)//100],3),
                p99=round(seq[(99*len(seq)-1)//100],3), max=round(seq[-1],3))


def stats(rows):
    keys = ("gpu_us","pre_us","post_us","primary_span_us","primary_local_us","primary_tail_us",
            "gap_us","join_after_last_us","worker_span_us","host_wait_us","legacy_worker_minus_primary_us")
    result = {k:distribution(r[k] for r in rows if k in r) for k in keys if any(k in r for r in rows)}
    return dict(traces=len(rows), copy_late=sum(r["gap_us"]>0 for r in rows),
                bytes=sum(r["bytes"] for r in rows), **result)


def clean(rows, start, end):
    return [r for r in rows if not r["audit"] and start <= r["game_frame"] <= end]


def summarize(rows, start=0, end=2**63):
    valid = clean(rows,start,end)
    require(valid, "no non-audit traces in time window")
    slow_key = "gpu_us" if "gpu_us" in valid[0] else "primary_span_us"
    slow = sorted(valid,key=lambda r:r[slow_key],reverse=True)[:10]
    return dict(traces=len(rows), audited=sum(r["audit"] for r in rows),
                first=valid[0]["game_frame"], last=valid[-1]["game_frame"],
                feedback=sum(bool(r["feedback"]) for r in valid),
                resets=sum(r["reset"] for r in valid), overall=stats(valid),
                by_percent={str(p):stats([r for r in valid if r["percent"] == p])
                            for p in sorted(set(r["percent"] for r in valid))},
                slowest_by=slow_key, slowest=[{k:round(v,3) for k,v in row.items()
                                             if k not in ("tick2","period_ns")} for row in slow])


def verify(text: str, opts: dict):
    """Summary when only the live log is available. The CLI adds full GPU times."""
    return summarize(samples(text,opts))


def live(path):
    opts = json.loads((path/"plan.json").read_text(encoding="utf-8"))["options"]
    require(not opts.get("interpolate"), "comparison needs one draw per game frame")
    rows = samples((path/"game.log").read_text(encoding="utf-8",errors="replace"), opts)
    with (path/"frames.csv").open(encoding="utf-8",newline="") as source:
        frames = {}
        for f in csv.DictReader(source):
            n = int(f["game_frame"])
            require(n not in frames, "ambiguous frame match")
            frames[n] = f
    require(len(set(r["game_frame"] for r in rows)) == len(rows), "multiple traces for game frame")
    for row in rows:
        f = frames[row["game_frame"]]
        total, finish = int(f["gpu_us"]), int(f["gpu_end_us"])
        # Both values come from the primary graphics queue. CSV values are
        # rounded to microseconds. Never use a host clock for this subtraction.
        tick = row["tick2"] * row["period_ns"]
        post = finish - tick//1000
        pre = total - row["primary_span_us"] - post
        require(total>0 and min(pre,post)>=-2, "GPU join outside recorded frame")
        row.update(gpu_us=total, pre_us=pre, post_us=post, draws=int(f["draws"]),
                   pipeline_us=int(f["pipeline_us"]), shown=int(f["shown"]))
    return rows, opts


def compare(rows, old):
    by_game = {r["game_frame"]:r for r in old}
    pairs = [(r,by_game[r["game_frame"]]) for r in rows if r["game_frame"] in by_game]
    require(pairs and all(all(r[k] == o[k] for k in ("width","height","paths","bounces"))
                          for r,o in pairs), "missing or different workload")
    def paired(group):
        return dict(n=len(group), current=stats([r for r,_ in group]), previous=stats([o for _,o in group]),
                    gpu_saved_us=distribution(o["gpu_us"]-r["gpu_us"] for r,o in group))
    exact = [(r,o) for r,o in pairs if r["resources"] == o["resources"] and r["draws"] == o["draws"]]
    return dict(matched_game_frames=paired(pairs), same_resources_and_draws=paired(exact) if exact else None,
                note="Live GPU durations only. Matching game frames do not prove equal scenes or an FPS gain.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run",type=Path)
    parser.add_argument("--reference",type=Path,help="earlier native run along the same route")
    parser.add_argument("--fixed",type=Path,help="optional prior P6.3 frozen comparison, for context only")
    parser.add_argument("--start",type=int,default=0)
    parser.add_argument("--end",type=int,default=2**63)
    parser.add_argument("--out",type=Path)
    args = parser.parse_args()
    rows, opts = live(args.run)
    result = dict(id=opts["id"], **summarize(rows,args.start,args.end))
    if args.reference:
        old, prior = live(args.reference)
        require(opts["route"] == prior["route"] and opts["reverse"] == prior["reverse"],
                "different routes or primary devices")
        result["reference"] = dict(id=prior["id"], **compare(clean(rows,args.start,args.end),
                                                          clean(old,args.start,args.end)))
    if args.fixed:
        fixed = json.loads((args.fixed/"comparison.json").read_text(encoding="utf-8"))
        result["historical_frozen_context"] = dict(id=args.fixed.name, fastest_single=fixed["fastest_single"],
              p63_median_fps={k:v["p63"]["median"] for k,v in fixed["blocks"].items()})
    data = json.dumps(result,indent=2,allow_nan=False)
    if args.out:
        with args.out.open("x", encoding="utf-8") as file:
            file.write(data+"\n")
    else:
        print(data)


if __name__ == "__main__":
    main()
