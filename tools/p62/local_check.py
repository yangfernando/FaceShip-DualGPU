"""Verify cropped worker dispatch coverage, optional GPU counters and openness readbacks."""
import argparse
import json
import math
from pathlib import Path
import re
import struct
import sys


def require(ok, message):
    if not ok:
        raise ValueError(message)


def values(line):
    row = {}
    for pair in line.split()[1:]:
        k, sep, v = pair.partition("=")
        require(sep and k not in row, f"invalid local field {pair}")
        if k == "pci":
            row[k] = v
        elif k == "openness":
            words = [int(x) for x in v.split(",")]
            require(len(words) == 8 and all(0 <= x < 2**32 for x in words), "bad openness payload")
            row[k] = words
        else:
            require(v.isascii() and v.isdigit(), f"invalid local counter {pair}")
            row[k] = int(v)
    return row


def counts(width, rows, rate, phase, lo, hi):
    """Derive counts independently from source-pixel arithmetic progressions."""
    dx, dy = phase % rate, phase // rate
    xs = len(range(dx, width, rate))
    ys = len(range(lo*rate+dy, min(hi*rate, rows), rate))
    probes_x = len(range(3, width, 8))
    probes = probes_x * len(range(3, rows, 8))
    start = lo*rate + (3 - lo*rate) % 8
    overlap = probes_x * len(range(start, min(rows, hi*rate), 8)) if dx == dy == 3 % rate else 0
    return xs*ys, probes-overlap, probes


def verify(text: str, opts: dict):
    require("[local-error]" not in text and "[p3-error]" not in text, "local worker or bridge failed")
    local = bool(opts.get("local_worker"))
    requests = set(opts.get("frames") or [])
    entries, audits, dispatches, bridge = {}, {}, {}, {}
    raster = dict(draw_events=0, omitted=0, copies=0, reads_skipped=0, peeks_skipped=0)
    for line in text.splitlines():
        tag = line.partition(" ")[0]
        if tag == "[p4-raster]":
            row = values(line)
            for name in ("omitted", "copies", "reads_skipped", "peeks_skipped"):
                raster[name] += row[name]
            raster["draw_events"] += 1
        elif tag in ("[p4-local]", "[p4-local-audit]", "[p3-dispatch]"):
            row = values(line)
            n = row["trace_frame"]
            if tag == "[p3-dispatch]" and not row["worker"]:
                continue
            target = entries if tag == "[p4-local]" else audits if tag == "[p4-local-audit]" else dispatches
            key = (n, row["worker"]) if target is audits else n
            require(key not in target, f"duplicate {tag} {key}")
            target[key] = row
        elif tag == "[p3-bridge]":
            part = {k:int(v) for k,v in re.findall(r"\b(trace_frame|game_frame|bytes)=(\d+)", line)}
            require(part["trace_frame"] not in bridge, "duplicate bridge entry")
            bridge[part["trace_frame"]] = part
    if not opts.get("dual", opts.get("require_dual", False)):
        require(not (entries or audits or dispatches or bridge or raster["draw_events"]), "unexpected worker")
        return {"enabled": False, "traces": 0}
    require(entries and set(entries) == set(dispatches) == set(bridge) == set(range(1, len(entries)+1)),
            "incomplete local trace sequence")
    require((raster["draw_events"] >= len(entries) if local else raster["draw_events"] == 0),
            "missing or unexpected raster activity")
    finished = re.findall(r"^\[p2-mirror\] complete draws=(\d+) traces=(\d+)$", text, re.M)
    if finished:
        require(len(finished) == 1 and int(finished[0][1]) == len(entries)
                and (not local or int(finished[0][0]) == raster["draw_events"]), "incomplete local log")
    totals = dict(dense=0, sparse=0, stats=0, primary=0, full=0, direct_stores=0, layer=0, exports=0, bytes=0)
    checked = []
    for n, r in entries.items():
        d, b = dispatches[n], bridge[n]
        w, h, rate, phase = r["width"], r["rows"], r["rate"], r["phase"]
        lo, hi, game = r["lo"], r["hi"], r["game_frame"]
        require(r["worker"] == d["worker"] == 1 and r["enabled"] == int(local)
                and game == d["game_frame"] == b["game_frame"] and r["pci"] == d["pci"]
                and w == opts["width"] and h > 0 and rate == d["rate"] == opts["rate"]
                and phase == d["phase"] and 0 <= phase < rate**2, f"bad local tag {n}")
        tw, th = math.ceil(w/rate), math.ceil(h/rate)
        require((tw, th, lo, hi) == (d["trace_width"], d["trace_height"], d["worker_lo"], d["worker_hi"])
                and 0 <= lo < hi <= th, f"wrong source ownership {n}")
        dense, sparse, stats = counts(w,h,rate,phase,lo,hi)
        if not local:
            dense, sparse = w*h, 0
        require((dense, sparse, stats, dense+sparse, w*h, tw*(hi-lo)) ==
                tuple(r[k] for k in ("dense","sparse","stats","primary","full","exports")),
                f"dispatch counter mismatch {n}")
        require(r["bytes"] == b["bytes"] == tw*(hi-lo)*(24 if opts["direct"] else 16) and r["direct_stores"] == (tw*(hi-lo) if opts["direct"] else 0 if local else w*h)
                and r["layer"] in ((0,) if local else (0,1)), f"export size, direct stores or layer mismatch {n}")
        for key in totals:
            totals[key] += r[key]
        if game in requests:
            first = audits.pop((n, 0), None)
            second = audits.pop((n, 1), None)
            require(first and second and first["game_frame"] == second["game_frame"] == game,
                    f"missing GPU audit {n}")
            require(first["openness"] == second["openness"], f"openness mismatch {n}")
            require(all(first[k] == 0 for k in ("dense","sparse","stats","hits")),
                    f"unexpected primary atomics {n}")
            lit, seen, op, _, sky, rays, roof, _ = first["openness"]
            require(lit <= 255*seen and seen <= stats and sky <= rays <= stats and
                    all(math.isfinite(struct.unpack("<f",struct.pack("<I",v))[0]) for v in (op,roof)),
                    f"invalid openness state {n}")
            if local:
                require([second[k] for k in ("dense","sparse","stats")] == [dense,sparse,stats]
                        and 0 <= second["hits"] <= dense+sparse, f"GPU atomics mismatch {n}")
            else:
                require(all(second[k] == 0 for k in ("dense","sparse","stats","hits")),
                        f"unexpected full-worker atomics {n}")
            checked.append({"trace_frame": n, "game_frame": game, "hits": second["hits"],
                            "openness": first["openness"]})
    require(not audits and {a["game_frame"] for a in checked} == requests, "unexpected or missing local audits")
    return dict(enabled=local, traces=len(entries), counters=totals, raster=raster, audits=checked,
                primary_fraction=totals["primary"]/totals["full"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    try:
        options = json.loads((args.folder / "plan.json").read_text(encoding="utf-8-sig"))
        result = verify((args.folder/"game.log").read_text(encoding="utf-8", errors="replace"),
                        options["options"] | {"dual": options["dual"]})
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"FAIL: {error}")
