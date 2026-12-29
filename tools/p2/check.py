"""Recheck GPU captures, physical devices, split intervals and timestamps offline."""
import argparse
import json
import math
import re
import statistics
import sys
from pathlib import Path

from build import BUILD, COMMIT, ROOT, digest
sys.path.insert(0, str(BUILD / "python"))
import numpy as np

CARDS = {"primary": ("01:00.0", "d0f51a41a2a7e01d0adb68bdf0545829"),
         "worker": ("03:00.0", "add2d63fe1730773e0da7805d10d706e")}
PLANES = ("around", "specular")


def require(value, message):
    if not value:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def compare_images(a, b, w, h, split):
    x, y = [np.memmap(path, dtype="<u2", mode="r", shape=(h, w, 4)) for path in (a, b)]
    changes = seam = 0
    squared = peak = 0.0
    first = None
    for r in range(0, h, 128):
        ax, bx = x[r:r+128], y[r:r+128]
        for plane in (ax, bx):
            require(not np.any((plane & 0x7c00) == 0x7c00), f"nonfinite output near row {r}")
            require(not np.any(np.all(plane == 0xfbff, axis=2)), f"unwritten pixel near row {r}")
        if np.array_equal(ax, bx):
            continue
        different = np.any(ax != bx, axis=2)
        if first is None:
            i = int(np.argmax(different))
            first = [i % w, r + i // w]
        changes += int(different.sum())
        seam += int(different[max(0, split-16-r):max(0, split+16-r)].sum())
        diff = ax.view("<f2").astype("f4") - bx.view("<f2").astype("f4")
        squared += float(np.sum(diff**2, dtype="f8"))
        peak = max(peak, float(np.max(np.abs(diff))))
    return dict(changed=changes, seam=seam, first=first, max_abs=peak, rmse=math.sqrt(squared/(w*h*4)))


def sample(path, opts):
    m = load(path)
    role, game, trace = m["role"], m["game_frame"], m["trace_frame"]
    require(path.name == f"{role}-g{game}-t{trace}.json" and m["schema"] == "faceship.p2.v1",
            f"unexpected metadata {path.name}")
    require((m["pci"], m["uuid"]) == CARDS[role], "unverified physical adapter")
    w, h, rate = m["width"], m["rows"], m["rate"]
    tw, th = (w+rate-1)//rate, (h+rate-1)//rate
    split = min(th-1, max(1, th*opts["split"]//100))
    require(w == opts["width"] and 0 < h <= math.ceil(w*9/16*528/456), "extent")
    require((tw, th, split) == (m["trace_width"], m["trace_height"], m["split_y"]), "split")
    require((rate, m["paths"], m["bounces"]) == (opts["rate"], opts["paths"], 4), "budget")
    require(m["phase"] == ((0,3,1,2)[trace % 4] if rate == 2 else 0), "phase")
    n = m["records"]
    require(n > 0 and len(m["parts"]) == 6 and sum(m["parts"]) == n, "records")
    sizes = dict(met=w*h*20, emits=n*32, gathered=n*36+4, openness=32,
                 records=n*m["record_bytes"], constants=128)
    sizes.update({f"{kind}_{plane}":tw*th*8 for kind in ("full","split") for plane in PLANES})
    files = {k:path.with_suffix(f".{k}.bin") for k in sizes}
    for k, size in sizes.items():
        require(files[k].stat().st_size == size, f"invalid length {files[k]}")
    words = np.fromfile(files["constants"], dtype="<u4")
    require(words[[10,11,12,13,15,23,25,26]].tolist() ==
            [w,h,trace,4,n,opts["paths"],rate,m["phase"]], "GPU push constants mismatch")
    met = np.memmap(files["met"], dtype="<u4", mode="r", shape=(h,w,5))
    hits = 0
    for r in range(0, h, 128):
        block = met[r:r+128]
        hit = block[:,:,0] != 0xffffffff
        hits += int(hit.sum())
        require(not np.any((block[:,:,0] >= n) & hit), "invalid hit record")
    gathered = np.fromfile(files["gathered"], dtype="<u4")
    count = int(gathered[n*8])
    ids = gathered[n*8+1:n*8+1+count].tolist()
    require(count <= n and len(set(ids)) == count and all(0 <= i < n for i in ids), "emitter list")
    op = np.fromfile(files["openness"], dtype="<f4")[[2,6]]
    require(np.isfinite(op).all(), "openness")
    diff = {p: compare_images(files["full_"+p], files["split_"+p], tw, th, split) for p in PLANES}
    return dict(meta=m, hits=hits, lights=ids, sky=op.tolist(), hashes={k:digest(f) for k,f in files.items()},
                partition=diff), files


def timers(text, opts):
    records = {}
    require("[p2-split-error]" not in text, "timestamp query failed")
    for line in text.splitlines():
        if not line.startswith("[p2-split] "):
            continue
        fields = dict(re.findall(r"(\w+)=([^ ]+)", line))
        require(fields["worker"] in ("0","1") and fields["audit"] in ("0","1") and
                0 <= int(fields["slot"]) < 3, "invalid timer tag")
        role = ("primary","worker")[int(fields["worker"])]
        serial, game = int(fields["trace_frame"]), int(fields["game_frame"])
        key = role, serial
        require(key not in records and fields["pci"] == CARDS[role][0], "duplicate timer / wrong adapter")
        require(int(fields["rate"]) == opts["rate"] and int(fields["paths"]) == opts["paths"], "budget")
        h = int(fields["height"])
        bits, ns = int(fields["bits"]), float(fields["period_ns"])
        require(1 <= bits <= 64 and math.isfinite(ns) and ns > 0 and
                all(0 <= int(fields[f"tick{j}"]) < 1<<bits for j in range(3)), "invalid clock")
        require(int(fields["width"]) == (opts["width"]+opts["rate"]-1)//opts["rate"] and h > 1, "invalid timer extent")
        require(int(fields["split"]) == min(h-1,max(1,h*opts["split"]//100)), "timer split")
        require(int(fields["phase"]) == ((0,3,1,2)[serial%4] if opts["rate"] == 2 else 0), "phase")
        values = []
        for i,k in enumerate(("top_us","bottom_us")):
            ticks = int(fields[f"tick{i+1}"]) - int(fields[f"tick{i}"])
            dt = (ticks % (1 << bits)) * ns / 1000
            require(0 <= dt < 1e7 and abs(dt-float(fields[k])) < 1e-5, "invalid split time")
            values.append(dt/1000)
        records[key] = (game, int(fields["audit"]), *values)
    return records


def evaluate(folder, span=None):
    plan, launch = load(folder/"plan.json"), load(folder/"report.json")
    require(launch["passed"] and launch["exit_code"] == 2, "launch or PT failure")
    require(plan["build"]["commit"] == COMMIT and plan["build"]["exe"] == plan["exe_sha256"], "build mismatch")
    opts = plan["options"]
    require(plan["env"]["SB4_P2_SPLIT"] == str(opts["split"]) and
            (plan["env"].get("SB4_P2_MIRROR") == "1") == opts["mirror"], "launch mode")
    require(plan["env"].get("SB4_P2_FRAMES", "") == ",".join(map(str, sorted(set(opts["frames"] or ())))),
            "frame selection")
    roles = list(CARDS) if opts["mirror"] else ["primary"]
    text = (folder/"game.log").read_text(encoding="utf-8", errors="replace")
    require(not any(s in text for s in ("[p2-error]", "P2 mismatch", "[crash]", "[p2-readback] write failed",
                                        "[p2-readback] device did not idle", "[render] path tracing is off")),
            "GPU, renderer or audit error")
    devices = re.findall(r"^\[p2-device\] worker=(true|false) pci=(\S+) uuid=(\w+) luid=(\w+) family=\d+ mirror=(true|false)$",text,re.M)
    require(len(devices) == len(roles), "missing or extra devices")
    for role in roles:
        identity = [(pci,uuid) for flag,pci,uuid,luid,dual in devices if (flag == "true") == (role == "worker")
                    and (dual == "true") == opts["mirror"]]
        require(identity == [CARDS[role]], "device log mismatch")
    times = timers(text, opts)
    require(times and opts["split"], "missing split draws")
    summary, samples, files, pairs, errors = {}, {}, {}, {}, []
    for role in roles:
        seq = sorted(i for r,i in times if role == r)
        require(seq and seq == list(range(1,seq[-1]+1)), f"missing {role} timestamps")
        summary[role] = dict(traces=len(seq), audited=sum(times[role,i][1] for i in seq))
        if role == "worker":
            require(len(seq) == summary["primary"]["traces"] and all(
                times[role,i][:2] == times["primary",i][:2] for i in seq), "mirror drift")
            require(len({d[3] for d in devices}) == 2 and
                    "[p2-mirror] ready master=01:00.0 worker=03:00.0 worker_surface=false worker_swapchain=false" in text,
                    "invalid worker configuration")
            completed = re.findall(r"^\[p2-mirror\] complete draws=(\d+) traces=(\d+)$",text,re.M)
            require(len(completed) == 1 and int(completed[0][1]) == len(seq) <= int(completed[0][0]),
                    "unfinished mirror")
        if span:
            require(not opts["frames"] and not opts["mirror"], "timing requires a separate single-card run")
            draws = [times[role,i] for i in seq if span[0] <= times[role,i][0] <= span[1]]
            require(draws and min(t[0] for t in draws) == span[0] and max(t[0] for t in draws) == span[1], "incomplete interval")
            top, bottom = (statistics.fmean(d[j] for d in draws) for j in (2,3))
            summary[role].update(window=span, count=len(draws), top_ms=top, bottom_ms=bottom,
                                 top_share=top/(top+bottom), slower_ms=statistics.fmean(max(d[2:]) for d in draws))
    for path in sorted((folder/"p2").glob("*.json")):
        data, blobs = sample(path, opts)
        m = data["meta"]
        key = m["role"], m["trace_frame"]
        require(key not in samples and times[key][:2] == (m["game_frame"],1), "metadata not linked to timer")
        samples[key], files[key] = data, blobs
        if not m["full_split_equal"] or any(d["changed"] for d in data["partition"].values()):
            errors.append(f"{path.name}: partition differs")
    require(set(samples) == {k for k,t in times.items() if t[1]}, "incomplete readback")
    for role in roles:
        found = {d["meta"]["game_frame"] for (r,_),d in samples.items() if r == role}
        require(found == set(opts["frames"] or ()), f"{role}: requested frames {opts['frames']}, found {sorted(found)}")
    for role,i in sorted(samples):
        if role != "worker":
            continue
        left, right = samples["primary",i], samples[role,i]
        a, b = left["meta"], right["meta"]
        keys = "game_frame trace_frame resources width rows rate paths bounces phase trace_width trace_height split_y records record_bytes textures samplers parts".split()
        fields = [k for k in keys if a[k] != b[k]]
        changed = [k for k in left["hashes"] if left["hashes"][k] != right["hashes"][k]]
        diff = {p: compare_images(files["primary",i]["full_"+p], files[role,i]["full_"+p],
                a["trace_width"],a["trace_height"],a["split_y"]) for p in PLANES}
        pairs[i] = dict(fields=fields, buffers=changed, outputs=diff)
        if fields or changed:
            errors.append(f"mirror {i}: {fields} {changed}")
    return dict(passed=not errors, errors=errors, options=opts, summary=summary, pairs=pairs,
                captures=list(samples.values()), executable=plan["exe_sha256"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id")
    parser.add_argument("--window", nargs=2, type=int)
    args = parser.parse_args()
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",args.id), "invalid id")
    folder = ROOT/"runs"/args.id
    report = evaluate(folder,args.window)
    out = folder/"p2-check.json"
    if out.exists():
        require(json.loads(json.dumps(report)) == load(out), "saved report mismatch")
    else:
        out.write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")
    print(json.dumps({k:v for k,v in report.items() if k != "captures"}, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
