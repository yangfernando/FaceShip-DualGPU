"""Verify P6.2 dual submission order, ownership, transport accounting and retired timestamps."""
from collections import Counter
import math
import re

EVENTS = {
    "[p3-timing]": "trace_frame game_frame worker slot pci audit local_us tail_us bits period_ns tick0 tick1 tick2",
    "[p3-segment]": "trace_frame game_frame slot index lo hi",
    "[p3-dispatch]": ("worker pci game_frame trace_frame slot trace_width trace_height split_y master_lo "
                      "master_hi worker_lo worker_hi paths rate phase bounces dispatches audit full flip"),
    "[p3-bridge]": ("trace_frame game_frame slot worker_f primary_f width height split reverse segments "
                    "bytes ready_wait_us consume_wait_us merge_submit_us host_wait_us resources paths rate phase bounces"),
}
SCHEMA = {k: set(v.split()) for k, v in EVENTS.items()}
FAULTS = ("[p3-error]", "[p3-inject]", "[p2-error]", "[p2-split-error]", "[crash]",
          "[p2-split]", "path tracing is off", "device lost", "VK_ERROR_DEVICE_LOST")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def parse(kind, items):
    result = {}
    for token in items:
        name, sep, value = token.partition("=")
        require(sep and name not in result and value, f"invalid {kind} field: {token}")
        if name == "pci":
            result[name] = value
        elif name.endswith("_us") or name == "period_ns":
            number = float(value)
            require(math.isfinite(number) and number >= 0, f"invalid {name}")
            result[name] = number
        else:
            require(value.isascii() and value.isdigit(), f"expected integer {token}")
            result[name] = int(value)
    require(result.keys() == SCHEMA[kind], f"{kind} keys differ: {result.keys() ^ SCHEMA[kind]}")
    return result


def expect(row, **expected):
    for name, value in expected.items():
        require(row[name] == value, f"trace {row['trace_frame']} {name}={row[name]}, expected {value}")


def intervals(row):
    bits, period = row["bits"], row["period_ns"]
    require(1 <= bits <= 64 and 0 < period <= 1e6, "invalid GPU clock")
    ticks = [row[f"tick{i}"] for i in range(3)]
    require(all(t < 1 << 64 for t in ticks), "oversized timestamp")
    for i, name in enumerate(("local_us", "tail_us")):
        delta = (ticks[i + 1] - ticks[i]) % (1 << bits)
        us = delta * period / 1000
        require(0 <= us < 1e7 and abs(us - row[name]) <= 0.000001,
                f"trace {row['trace_frame']} bad {name}")
    require(row["local_us"] > 0, "no local trace time")
    return bits, period


def verify(text: str, opts: dict, plans: dict):
    """Validate a dual run. GPU slots and the transport ring advance independently."""
    for fault in FAULTS:
        require(fault not in text, f"invalid run marker: {fault}")
    require(not opts.get("stale") and not opts.get("fail_probe"), "injected test is not a valid run")
    width, rate, paths = opts["width"], opts["rate"], opts["paths"]
    percent = opts["split"]
    require(256 <= width <= 8192 and rate in (1, 2) and 1 <= paths <= 8 and 1 <= opts["bounces"] <= 8
            and 1 <= percent <= 99, "invalid P3 options")
    max_height = math.ceil((width * 9 / 16 + 4) * 528 / (456 * rate))
    flip = int(bool(opts.get("flip")))
    pci = ("01:00.0", "03:00.0")
    if opts.get("reverse"):
        pci = pci[::-1]
    wanted = set(opts.get("frames") or [])
    slots, phases, clocks = Counter(), Counter(), {}
    frame = 1
    pending, timings = [], {}
    batches = []
    completed = set()
    for line in text.splitlines():
        if line.startswith("[p2-mirror] complete"):
            marker = re.fullmatch(r"\[p2-mirror\] complete draws=(\d+) traces=(\d+)", line)
            require(marker and int(marker[1]) >= int(marker[2]), "invalid mirror completion")
            completed.add(int(marker[2]))
        if not line.startswith("[p3-"):
            continue
        kind, *items = line.split()
        if kind not in SCHEMA:
            continue
        row = parse(kind, items)
        serial = row["trace_frame"]
        if kind == "[p3-timing]":
            role = row["worker"]
            require(role in (0, 1) and 0 < serial < frame and (serial, role) not in timings,
                    f"duplicate/early timestamp {serial}, worker={role}")
            timings[serial, role] = row
            continue
        require(frame == serial, f"out of order or missing trace {frame}")
        pending.append((kind, row))
        require(len(pending) <= 7, f"too many dispatch records for trace {serial}")
        if kind == "[p3-dispatch]" and not row["worker"]:
            batches.append(pending)
            pending = []
            frame += 1
    require(not pending and len(batches) >= 4, "incomplete frame or no host ring wrap")
    require(not completed or completed == {len(batches)}, "trace count differs from renderer")
    require(len(timings) == len(batches) * 2, "timestamp count mismatch")
    rows = []
    for serial, batch in enumerate(batches, 1):
        labels = [kind for kind, _ in batch]
        require(labels[-3:] == ["[p3-dispatch]", "[p3-bridge]", "[p3-dispatch]"]
                and all(k == "[p3-segment]" for k in labels[:-3]), f"bad phase order {serial}")
        worker, bridge, primary = [r for _, r in batch[-3:]]
        game, h, w = primary["game_frame"], primary["trace_height"], primary["trace_width"]
        require(not rows or game >= rows[-1]["game_frame"], f"game frame decreased at {serial}")
        require(2 <= h <= max_height and w == math.ceil(width / rate), f"invalid trace size {w}x{h}")
        target = int(plans[serial]["percent"]) if opts["adaptive"] else percent
        cut = min(h - 1, max(1, h * target // 100))
        master, other = ((cut, h), (0, cut)) if flip else ((0, cut), (cut, h))
        lo, hi = other
        segments = min(4, hi - lo)
        phase = (0, 3, 1, 2)[serial % 4] if rate == 2 else 0
        audit = int(game in wanted)
        budget = dict(game_frame=game, rate=rate, paths=paths, phase=phase, bounces=opts["bounces"])
        for role, dispatch in enumerate((primary, worker)):
            expect(dispatch, **budget, worker=role, pci=pci[role], audit=audit, full=audit if not role else 0,
                   trace_width=w, trace_height=h, split_y=cut, master_lo=master[0], master_hi=master[1],
                   worker_lo=lo, worker_hi=hi, dispatches=segments if role else 1, flip=flip)
            require(0 <= dispatch["slot"] < 3, "invalid renderer slot")
            clock = timings[serial, role]
            expect(clock, game_frame=game, slot=dispatch["slot"], pci=pci[role], audit=audit)
            props = intervals(clock)
            require(clocks.setdefault(role, props) == props, "GPU timestamp properties changed")
        require(len(batch) == segments + 3, "missing worker segment")
        for i, (_, segment) in enumerate(batch[:-3]):
            expect(segment, index=i, game_frame=game, slot=worker["slot"],
                   lo=lo+(hi-lo)*i//segments, hi=lo+(hi-lo)*(i+1)//segments)
        host_slot = (serial - 1) % 3
        expect(bridge, **budget, slot=host_slot, worker_f=worker["slot"], primary_f=primary["slot"],
               width=w, height=h, split=cut, reverse=flip, segments=segments, bytes=w*(hi-lo)*(24 if opts["direct"] else 16))
        require(bridge["resources"] < 1 << 64, "invalid resource signature")
        wait, ready, consume, submit = (bridge[k+"_us"] for k in
                                        ("host_wait", "ready_wait", "consume_wait", "merge_submit"))
        require(abs(ready + consume - wait) <= 0.001001 and submit >= ready
                and (serial > 3 or consume == 0), f"invalid bridge wait accounting {serial}")
        slots[host_slot] += 1
        phases[phase] += 1
        rows.append(dict(trace_frame=serial, game_frame=game, bytes=bridge["bytes"],
                         host_wait_us=wait, ready_wait_us=ready, consume_wait_us=consume,
                         merge_submit_us=submit, local_us=timings[serial, 0]["local_us"],
                         tail_us=timings[serial, 0]["tail_us"], worker_us=timings[serial, 1]["local_us"],
                         worker_tail_us=timings[serial, 1]["tail_us"], audit=audit, slot=host_slot, resources=bridge["resources"],
                         primary_slot=primary["slot"], worker_slot=worker["slot"], trace_width=w,
                         trace_height=h, split_y=cut, phase=phase, segments=segments))
    observed = {r["game_frame"] for r in rows if r["audit"]}
    require(observed == wanted, f"missing requested audit frames: {sorted(wanted - observed)}")
    summary = dict(traces=len(rows), audited=sum(r["audit"] for r in rows), audit_frames=sorted(observed),
                   bytes=sum(r["bytes"] for r in rows), host_slots=dict(slots), phases=dict(phases),
                   primary_pci=pci[0], worker_pci=pci[1], flip=bool(flip), split=percent,
                   segments=sum(r["segments"] for r in rows))
    return summary, rows
