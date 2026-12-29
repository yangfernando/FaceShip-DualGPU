"""Replay P6.4 live scheduling from GPU retirements and verify P6.3 native output offline."""
import argparse
from collections import Counter
import importlib.util
import json
import math
from pathlib import Path
import sys


def dependencies():
    def load(name, file):
        spec = importlib.util.spec_from_file_location("_p64_live_" + name, file)
        obj = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(obj)
        return obj

    original = sys.path.copy()
    try:
        build = load("build", Path(__file__).with_name("build.py"))
        base = load("p63", build.P63 / "check.py")
        base.require(base.ROOT == build.ROOT and base.build.COMMIT == build.COMMIT,
                     "P6.3 and P6.4 source roots or revisions differ")
        return build, base
    finally:
        sys.path[:] = original


build, p63 = dependencies()
ROOT, require, match = build.ROOT, p63.require, p63.match


def mode(opts):
    a, old = opts["adaptive"], opts["legacy"]
    require(type(a) is bool and type(old) is bool and (a or not old), "invalid scheduler settings")
    return "legacy" if old else "p64" if a else "fixed"


def launch_mode(plan, report):
    selected = mode(plan["options"])
    env = plan["env"]
    require(report["scheduler"] == selected and
            env.get("SB4_P64", "0") == str(int(selected == "p64")) and
            env.get("SB4_ADAPTIVE", "0") == str(int(selected != "fixed")),
            "scheduler differs between request, launch and report")
    return selected


def close(row, **values):
    for key, expected in values.items():
        value = float(row[key])
        require(math.isfinite(value) and abs(value-expected) < 0.000002,
                f"trace {row['trace_frame']} {key}={value}, expected {expected}")


def feedback(data, serial, early, modern):
    """Reconstruct retired costs from raw ticks. Never subtract clocks on different GPUs."""
    devices = []
    for role in (0, 1):
        timing = data["p3-timing"][serial, role]
        mask = (1 << timing["bits"]) - 1
        local, tail = [((timing[f"tick{i+1}"]-timing[f"tick{i}"]) & mask)
                       * float(timing["period_ns"]) / 1000 for i in (0, 1)]
        dma = data["p41-dma"][serial, role]
        bits, scale = dma["bits"], float(dma["period_ns"])/1000
        origin = timing["tick0"]
        work = p63.clock_pairs(dma["bounce_ticks"], dma["segments"] if role else 1, origin, bits)
        copies = p63.clock_pairs(dma["copy_ticks"], dma["segments"], origin, bits)
        if early:
            packet = data["p63-early"][serial, role]
            copies = p63.clock_pairs(packet["direct_ticks"], 1, origin, bits) + copies
        busy = sum(b-a for a, b in work) * scale
        total = sum(b-a for a, b in copies) * scale
        overlap = sum(max(0, min(b,y)-max(a,x)) for a,b in work for x,y in copies) * scale
        if modern and (not 0 < local < 100_000 or not 0 < total < 100_000 or
                       max(tail, busy, overlap) >= 100_000 or overlap > min(total, busy)+0.01):
            return None
        devices.append((local, tail, busy, max(0., total-overlap)))
        if not role:
            half = 1 << (bits-1)
            delta = (copies[-1][1]-work[-1][1]+half) % (half*2)-half
            gap = delta * float(dma["period_ns"]) / 1000
            if modern and (abs(gap) >= 100_000 or not -local-50 <= gap <= tail+50):
                return None
    (pl, pt, pb, incoming), (wl, wt, wb, outgoing) = devices
    primary = max(pl, pb)
    worker = max(wl+wt, wb+outgoing) + incoming
    tail = max(0., pt-incoming)
    if tail > max(50., 0.05*primary):
        worker = max(worker, primary+pt)
    if not (0 < primary < 1e7 and 0 < worker < 1e7 and 0 <= tail < 1e7):
        return None
    guard = max(0., wl+wt-pl)
    drive = max(gap, 0.) + min(gap+guard, 0.)
    error = min(4., max(-4., 50.*drive/(pl+wl)))
    return primary, worker, tail, gap, guard, error


def events(text):
    # Keep line positions so a timestamp appearing only after the decision
    # cannot retroactively qualify a sample. P6.3 also validates raw packets.
    tables = {tag:{} for tag in ("p44-plan", "p64-plan", "p3-bridge", "p3-dispatch",
                                  "p4-local", "p62-work", "p41-dma", "p63-early", "p3-timing")}
    for index, line in enumerate(text.splitlines()):
        if not line.startswith(("[p44-", "[p64-", "[p3-", "[p4-local]", "[p62-work]", "[p41-", "[p63-")):
            continue
        tag = line.partition(" ")[0][1:-1]
        if tag not in tables:
            require(not tag.startswith(("p64-", "p44-")), f"unexpected [{tag}]")
            continue
        (row,) = p63.audit.records(line, tag).values()
        n = row["trace_frame"]
        key = n if tag in ("p44-plan", "p64-plan", "p3-bridge", "p4-local") else (n, row["worker"])
        require(key not in tables[tag], f"duplicate [{tag}] {key}")
        tables[tag][key] = dict(row, position=index)
    return tables


def ownership(data, opts, serial, percent, after):
    bridge = data["p3-bridge"][serial]
    h, w, game = bridge["height"], bridge["width"], bridge["game_frame"]
    y = max(1, min(h-1, h*percent//100))
    match(bridge, split=y, reverse=int(opts["flip"]))
    top, bottom = (0, y), (y, h)
    primary, worker = (bottom, top) if opts["flip"] else (top, bottom)
    audit = int(game in (opts["frames"] or ()))
    local = data["p4-local"][serial]
    match(local, game_frame=game, lo=worker[0], hi=worker[1], worker=1)
    require(after < local["position"] < bridge["position"], f"late plan {serial}")
    for role, (lo, hi) in enumerate((primary, worker)):
        dispatch = data["p3-dispatch"][serial, role]
        match(dispatch, game_frame=game, split_y=y, audit=audit, trace_width=w, trace_height=h,
              master_lo=primary[0], master_hi=primary[1], worker_lo=worker[0], worker_hi=worker[1])
        require(after < dispatch["position"], f"dispatch before plan {serial}")
        if opts["direct"]:
            work = data["p62-work"][serial, role]
            transferred = w*(worker[1]-worker[0])
            match(work, game_frame=game, width=w, rows=h, lo=lo, hi=hi, audit=audit,
                  direct_pixels=w*(hi-lo), transferred=transferred, bytes=24*transferred)
            require(after < work["position"] < dispatch["position"], f"late direct plan {serial}")


def legacy_step(base, height, split, flip, primary, worker, filtered, percent, age):
    mp, wp = (height-split, split) if flip else (split, height-split)
    share = 100.*worker*mp/(worker*mp + primary*wp)
    target = 100.-share if flip else share
    lo, hi = min(base,20), max(base,80)
    filtered += 0.18*(max(lo, min(hi, target))-filtered)
    diff = filtered-percent
    if age >= 4 and abs(diff) >= 1.5:
        percent = min(hi, max(lo, percent + (2 if diff > 0 else -2)))
    return filtered, percent


def step(base, filtered, percent, error, streak, direction, age):
    lo, hi = min(20, base), max(80, base)
    filtered += 0.4*(max(lo, min(hi, percent+error))-filtered)
    sign = 1 if error >= 1.5 else -1 if error <= -1.5 else 0
    streak = max(-3, min(3, streak + sign)) if sign*streak > 0 else sign
    reverse = sign*direction < 0
    if abs(streak) >= 3 and (filtered-percent)*sign >= 1.5 and age >= (12 if reverse else 4):
        direction = sign
        percent = min(hi, max(lo, percent + sign*(1 if reverse else 2)))
        filtered, streak = float(percent), 0
    return filtered, percent, streak, direction


def verify_schedule(text, opts):
    selected = mode(opts)
    modern = selected == "p64"
    adaptive = selected != "fixed"
    require(not modern or (opts["early"] and opts["transfer"]=="both"), "P6.4 requires early DMA")
    data = events(text)
    bridges, plans, extra = (data[key] for key in ("p3-bridge", "p44-plan", "p64-plan"))
    serials = list(range(1, len(bridges)+1))
    require(serials and list(bridges) == serials and list(plans) == (serials if adaptive else [])
            and list(extra) == (serials if modern else []), "incomplete or unexpected plan history")
    endpoints = {(t, role) for t in serials for role in (0, 1)}
    for kind, enabled in (("p3-timing", True), ("p41-dma", True), ("p3-dispatch", True),
                          ("p62-work", opts["direct"]), ("p63-early", opts["early"])):
        require(data[kind].keys() == (endpoints if enabled else set()), f"wrong [{kind}] coverage")
    require(data["p4-local"].keys() == bridges.keys(), "wrong worker coverage")
    retirement = ("p3-timing", "p41-dma", "p63-early") if opts["early"] else ("p3-timing", "p41-dma")
    retired = {}
    for n in serials:
        positions = [data[k][n, r]["position"] for k in retirement for r in (0,1)]
        require(min(positions) > data["p3-dispatch"][n,0]["position"], f"premature retirement {n}")
        retired[n] = max(positions)

    history, ages, reasons, steps = Counter(), Counter(), Counter(), Counter()
    base = percent = opts["split"]
    epoch = moved = cuts = streak = direction = 0
    pending, rejected = [], set()
    for n, b in bridges.items():
        prev = -1 if n == 1 else data["p3-dispatch"][n-1,0]["position"]
        if not adaptive:
            ownership(data, opts, n, base, prev)
            history[base] += 1
            continue
        plan = plans[n]
        game, height = b["game_frame"], b["height"]
        audited = game in (opts["frames"] or ())
        before = after = plan["position"]
        require(plan["reset"] in (0,1), f"invalid reset {n}")
        reset = bool(plan["reset"])
        shape_changed = n == 1 or data["p4-local"][n]["rows"] != data["p4-local"][n-1]["rows"]
        require(reset or not shape_changed, f"missing extent reset at {n}")
        if modern:
            info = extra[n]
            require(info["cut"] in (0,1) and reset == (shape_changed or bool(info["cut"])),
                    f"incorrect camera/size reset {n}")
            cuts += info["cut"]
            after = info["position"]
            require(before < after, f"out of order decisions {n}")
        require(prev < before, f"precomputed plan {n}")
        if reset:
            pending.clear()
            percent = base
            filtered = float(base)
            streak = direction = 0
            epoch += 1
            moved = n
        prior = percent
        pending = [s for s in pending if n-s <= 12 and (not modern or s >= moved)]
        sample = 0
        if not (modern and audited):
            for candidate in reversed(pending):
                if retired[candidate] >= before or candidate in rejected:
                    continue
                values = feedback(data, candidate, opts["early"], modern)
                if values is not None:
                    sample = candidate
                    break
                rejected.add(candidate)
        primary = worker = tail = gap = guard = error = 0.
        source = 0
        if sample:
            ages[n-sample] += 1
            pending = [s for s in pending if s > sample]
            source = plans[sample]["percent"]
            primary, worker, tail, gap, guard, error = values
            if opts["flip"]:
                error = -error
            if modern:
                require(source == percent, f"stale source cut {sample}")
                filtered, percent, streak, direction = step(
                    base, filtered, percent, error, streak, direction, n-moved)
            else:
                filtered, percent = legacy_step(base, height, bridges[sample]["split"], opts["flip"],
                                                primary, worker, filtered, percent, n-moved)
            if prior != percent:
                moved = n
                steps[percent-prior] += 1
        else:
            reasons["reset" if reset else "audit" if modern and audited else "no_eligible_sample"] += 1
        common = dict(game_frame=game, percent=percent, split_y=b["split"], reset=int(reset),
                      epoch=epoch, feedback=sample)
        match(plan, **common, width=b["width"], height=height, base=base, flip=int(opts["flip"]),
              mode=("serial","primary","both").index(opts["transfer"]), rate=opts["rate"],
              paths=opts["paths"], bounces=opts["bounces"])
        close(plan, primary_us=primary, worker_us=worker, tail_us=tail, filtered=filtered)
        if modern:
            match(info, **common, audit=int(audited), resources=b["resources"], source_percent=source)
            require(str(info["step"]) == str(percent-prior), f"wrong step at {n}")
            close(info, gap_us=gap, guard_us=guard, error_pp=error, filtered=filtered)
        ownership(data, opts, n, percent, after)
        history[percent] += 1
        if not audited:
            pending.append(n)
    return dict(mode=selected, changes=sum(steps.values()), resets=epoch, feedback=sum(ages.values()),
                min=min(history), max=max(history), last=percent, histogram=dict(history),
                steps=dict(steps), cuts=cuts if modern else None, feedback_age=dict(ages),
                no_feedback=dict(reasons), rejected_samples=len(rejected))


def evaluate(name):
    # The P6.3 chain already binds the launch to the device identities, all
    # submissions, raw GPU ticks, exact image pairs and independent Met counts.
    result = p63.evaluate(name)
    folder = ROOT/"runs"/name
    plan, report = (p63.audit.read(folder/path) for path in ("plan.json", "report.json"))
    selected = launch_mode(plan, report)
    text = (folder/"game.log").read_text(encoding="utf-8", errors="replace")
    schedule = verify_schedule(text, plan["options"])
    require(report["plans"] == (result["summary"]["traces"] if selected != "fixed" else 0)
            and all(schedule[k] == v for k,v in result["schedule"].items()), "plan summary differs")
    for filename, key in (("plan.json", "plan"), ("report.json", "report"), ("game.log", "log")):
        require(build.digest(folder/filename) == result[key+"_sha256"], f"{filename} changed during replay")
    return dict(result, schema="faceship.p64.live.v1", schedule=schedule)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="+")
    parser.add_argument("--check", action="store_true", help="read-only verification")
    for_check = parser.parse_args(argv)
    for name in for_check.ids:
        result = evaluate(name)
        file = ROOT/"runs"/name/"p64-check.json"
        data = json.dumps(result, indent=2, allow_nan=False)
        if file.exists():
            require(p63.audit.read(file) == json.loads(data), "saved result differs")
        elif not for_check.check:
            with file.open("x", encoding="utf-8") as out:
                out.write(data+"\n")
        print(name, "traces", result["dma"]["traces"], "bytes", result["dma"]["bytes"],
              "image samples", len(result["samples"]), result["schedule"])


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as error:
        sys.exit(f"FAIL: {error}")
