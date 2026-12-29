"""Verify P4.1 fixed-work runs offline. Usage: perf.py ID [--out runs/<new-id>/perf.json]."""
import argparse
import csv
import importlib.util
import json
import math
import re
import statistics
import sys
from pathlib import Path


spec = importlib.util.spec_from_file_location("_p41_bench", Path(__file__).with_name("run.py"))
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)
scan = bench.scan
fixed = scan.perf
require, expect = fixed.require, fixed.expect
MODES = bench.MODES


def markers(lines, a):
    names = bench.order(a)
    tags = ("[p41-begin]", "[p41-stage]", "[p4-stage]", "[p4-stage-end]",
            "[p41-stage-end]", "[p41-complete]")
    points = [(i, s.split()[0], fixed.fields(s)) for i, s in enumerate(lines) if s.startswith(tags)]
    require([tag for _,tag,_ in points] == [tags[0]] + list(tags[1:5])*len(names) + [tags[-1]],
            "unexpected benchmark order or missing stage")
    for _, _, row in (points[0], points[-1]):
        expect(row, game_frame=a.frame, stages=len(names))
    count = a.warmup + 3*a.draws
    offset = points[1][2]["first_row"]
    prior = points[0][0]
    batches = []
    events = ("[p3-", "[p4-", "[p2-split]", "[p41-dma]")
    for index,name in enumerate(names):
        begin, p4, last, end = points[1+4*index:5+4*index]
        dual = name in MODES
        mode = MODES.index(name) if dual else 0
        split = 0 if name == "full" else a.split
        first = offset + index*count
        for item in (begin, end):
            expect(item[2], index=index, mode=mode, dual=int(dual), split=split, first_row=first)
        for item in (p4, last):
            expect(item[2], mode=2 if dual else int(split != 0), game_frame=a.frame, first_row=first)
        expect(last[2], draws=count)
        expect(end[2], draws=count)
        require(not any(s.startswith(events) for s in lines[prior+1:begin[0]]), "events between stages")
        require(p4[0] == begin[0]+1, "events before matching P4 stage")
        require(not any(s.startswith(events[:-1]) for s in lines[last[0]+1:end[0]]),
                "late P4 or P3 work beyond stage fence")
        batches.append((name, p4[0]+1, end[0], first))
        prior = end[0]
    require(not any(s.startswith(("[p4-", "[p41-dma]", "[p2-split]", *scan.dispatch.EVENTS))
                    for s in lines[prior+1:]), "late GPU or transfer evidence")
    return batches


def event(line):
    result = {}
    for word in line.split()[1:]:
        key, sep, value = word.partition("=")
        require(sep and key and value and key not in result, "malformed P4.1 evidence")
        if key in ("bounce_ticks", "copy_ticks", "granularity"):
            result[key] = [int(x) for x in value.split(",")]
        elif key in ("pci", "name", "sharing", "layout", "format"):
            result[key] = value
        elif key.endswith("_us") or key == "period_ns":
            result[key] = float(value)
            require(math.isfinite(result[key]) and result[key] >= 0, "invalid clock value")
        else:
            result[key] = int(value)
    return result


def check_queues(lines):
    devices = {}
    images = {}
    for line in lines:
        if line.startswith("[p41-queue] "):
            e = event(line)
            role = e["worker"]
            require(role in (0,1) and role not in devices, "invalid physical queue enumeration")
            expect(e, pci=("01:00.0", "03:00.0")[role], graphics=0, transfer=1, queue_index=0,
                   requested=2, calibrated=1, granularity=[1,1,1])
            require(e["flags"] & 7 == 4 and 36 <= min(e["graphics_bits"], e["transfer_bits"])
                    <= max(e["graphics_bits"], e["transfer_bits"]) <= 64, "invalid transfer family")
            devices[role] = e
        if line.startswith("[p41-image] "):
            e = event(line)
            role = e["worker"]
            require(role in devices and e["name"] in ("around", "specular"), "invalid shared image")
            expect(e, pci=devices[role]["pci"], graphics=0, transfer=1, format="rgba16f",
                   sharing="concurrent", layout="general")
            images[role, e["name"]] = (e["width"], e["height"])
    require(len(devices) == 2 and len(images) == 4, "incomplete devices or images")
    return devices, images


def dma_values(row):
    """Unwrap each queue relative to this adapter's first local bounce timestamp."""
    bits, period = row["bits"], row["period_ns"]
    require(36 <= bits <= 64 and 0 < period <= 1e6 and 1 <= row["segments"] <= 4, "invalid DMA clock")
    wrap, anchor = 1 << bits, row["bounce_ticks"][0]

    def spans(name, count):
        ticks = row[name]
        require(len(ticks) == count*2 and all(0 <= v < wrap for v in ticks), "invalid DMA tick count or range")
        signed = [((v-anchor+wrap//2) % wrap) - wrap//2 for v in ticks]
        require(signed == sorted(signed), "reversed queue timestamps")
        return list(zip(signed[::2], signed[1::2]))

    work = spans("bounce_ticks", row["segments"] if row["worker"] else 1)
    copy = spans("copy_ticks", row["segments"])
    scale = period / 1000
    if row["worker"]:
        require(all(c >= b for (_,b),(c,_) in zip(work,copy)), "worker copied unfinished band")
    overlap = sum(max(0, min(b,d) - max(a,c)) for a,b in work for c,d in copy)
    result = {"bounce_us":sum(b-a for a,b in work)*scale,
              "copy_us":sum(b-a for a,b in copy)*scale, "overlap_us":overlap*scale}
    for name,value in result.items():
        require(0 <= value < 1e7 and abs(row[name]-value) <= 1e-5, f"invalid DMA {name}")
    require(row["family"] or overlap == 0, "unexpected same-queue overlap")
    return result


def dma_samples(lines, devices, mode, trace, gpu, extra):
    by_serial = {(r["trace_frame"],role): seq for (seq,role),r in trace.items()}
    samples = {}
    for line in lines:
        if not line.startswith("[p41-dma] "):
            continue
        row = event(line)
        role = row["worker"]
        seq = by_serial.get((row["trace_frame"],role))
        require(seq is not None and (seq,role) not in samples, "duplicate or stale DMA event")
        t = trace[seq,role]
        device = devices[role]
        bits = min(device["graphics_bits"], device["transfer_bits"])
        expect(row, mode=mode, worker=role, family=int(mode>role), pci=t["pci"], slot=t["slot"],
               game_frame=t["game_frame"], segments=extra[seq-1]["segments"], bytes=extra[seq-1]["bytes"],
               bits=bits, period_ns=gpu[seq,role]["period_ns"])
        samples[seq,role] = dma_values(row)
    require(samples.keys() == trace.keys(), "missing DMA samples")
    return samples


def analyze(lines, a, rows, seconds):
    batches = markers(lines,a)
    devices, images = check_queues(lines)
    work = a.warmup + 3*a.draws
    controls = argparse.Namespace(**vars(a), splits=bench.order(a))
    raster = scan.freeze_frames(rows, controls, batches[0][3])
    coverage = scan.Coverage(a)
    first, scene, wall = None, None, 0
    results = {}
    for index,(name,start,end,offset) in enumerate(batches):
        dual = name in MODES
        cfg = argparse.Namespace(**vars(a))
        cfg.suite, cfg.require_dual, cfg.single = True, dual, not dual
        if name == "full":
            cfg.split = 0
        part = lines[start:end]
        body = "\n".join(part)
        identity, blocks, trace, gpu, audits = fixed.parse_fixed(body,cfg)
        require(identity["draws"] >= raster > 0 and blocks[0]["first_row"] == offset,
                "raster count or frame offset mismatch")
        identity["raster_draws"] = raster
        require(scene is None or identity == scene, "snapshot drift between stages")
        scene = identity
        serial = trace[1,0]["trace_frame"]
        if first is None:
            first = serial
        require(serial == first + index*work, "global trace serial gap")
        if dual:
            require(not any(s.startswith("[p2-split]") for s in part), "local split in dual")
            extra = coverage.collect(lines[start if index else 0:end],a.split,trace)
            dma = dma_samples(part,devices,MODES.index(name),trace,gpu,extra)
        else:
            require(not any(s.startswith(("[p3-", "[p41-dma]", "[p2-mirror]")) for s in part),
                    "active worker in single-device control")
            extra = fixed.transport_rows(body,cfg,trace)
            dma = {}
        for seq in range(1,work+1):
            primary = gpu[seq,0]
            require(sum(primary[k+"_us"] for k in ("pre","bounce","post")) <= rows[offset+seq-1]["gpu_us"]+1.001,
                    "PT times exceed full GPU duration")
            if extra:
                band = extra[seq-1]
                k1,k2 = ("local_us","tail_us") if dual else ("top_us","bottom_us")
                require(band[k1]+band[k2] <= primary["bounce_us"]+0.001, "primary band outside bounce")
                if dual:
                    require(band["worker_us"]+band["worker_tail_us"] <= gpu[seq,1]["bounce_us"]+0.001,
                            "worker band outside bounce")
                    for role in (0,1):
                        require((gpu[seq,role]["bits"],gpu[seq,role]["period_ns"]) == coverage.clocks[role],
                                "P3 and P4 clocks differ")
        wall += sum(b["wall_ns"] for b in blocks)
        result = dict(id=a.id+":"+name, stage=index, first_row=offset, trace_start=serial,
                      trace_count=work, split=cfg.split, active_devices=2 if dual else 1)
        if a.audit:
            result["readback"] = audits[0]
        else:
            metrics = []
            for block in blocks:
                row0, n = block["first_row"], block["draws"]
                delta = row0-offset
                samples = {(j,r):gpu[delta+j,r] for j in range(1,n+1) for r in range(1+int(dual))}
                metric = fixed.summarize_block(block,rows[row0:row0+n],samples,extra[delta:delta+n],dual)
                if dual:
                    for role,device in enumerate(("primary","worker")):
                        data = [dma[i,role] for i in range(delta+1,delta+n+1)]
                        metric[device]["dma"] = {key+"_ms":fixed.stats(r[key+"_us"] for r in data)
                                                  for key in ("bounce","copy","overlap")}
                metrics.append(metric)
            result.update(warmup=metrics[0],trials=metrics[1:],
                          median_wall_fps=statistics.median(m["wall_fps"] for m in metrics[1:]))
        results[name] = result
    require(wall <= seconds*1e9, "timed work exceeds process lifetime")
    require(all(v == (a.width//a.rate, math.ceil(scene["rows"]/a.rate)) for v in images.values()),
            "shared targets do not match frozen dimensions")
    complete = [fixed.fields(s.partition(" ")[2]) for s in lines if s.startswith("[p2-mirror] complete ")]
    require(complete == [dict(draws=batches[0][3]+len(a.modes)*work, traces=coverage.next-1)],
            "dual draw and trace totals mismatch")
    if a.audit:
        require(all(r["readback"] == results["split"]["readback"] for r in results.values()),
                "per-mode image readbacks differ")
        comparison = {"identical_readback":True}
    else:
        comparison = {name:{"vs_"+base:fixed.pair(results[base],results[name])
                            for base in ("split","serial","full") if base in results and base != name}
                      for name in a.modes}
    return dict(order=bench.order(a), scene=scene, stages=results, comparison=comparison,
                formal_counts=not a.audit and a.warmup>=300 and a.draws>=1000)


def verify(name):
    require(re.fullmatch(bench.launch.ID,name), "invalid ID")
    folder = (bench.RUNS/name).resolve()
    require(folder.parent == bench.RUNS.resolve(), "outside runs")
    plan, report = [bench.old.read(folder/f) for f in ("plan.json","report.json")]
    require(report.get("schema") == bench.SCHEMA and plan.get("env", {}).get("SB4_P41_BENCH") == "1",
            "expected a P4.1 fixed-work run from tools/p41/run.py")
    a = argparse.Namespace(**plan["options"])
    bench.validate(a)
    require(a.id == name and report["passed"] is True
            and report["timeout"] is False and report["exit_code"] == 0 and report["dual"] is True
            and report["audit"] is a.audit and 0 < report["process_seconds"] <= a.timeout + 2, "invalid launch")
    require(plan["build"] == bench.launch.manifest() and plan["exe_sha256"] == plan["build"]["exe"]
            and plan["input"] == dict(game_id="SB4E01", entry="0x80004050", dol_sha256=bench.old.DOL),
            "different build or input")
    required = {"game.log","frames.csv","plan.json","settings.toml","probe.json","devices.json",
                "probe.status.json","devices.status.json"}
    require(required.issubset(report["digests"]), "missing launch artifact")
    for filename,h in report["digests"].items():
        f = (folder/filename).resolve()
        require(f.parent == folder and bench.build.digest(f) == h, f"modified evidence {filename}")
    config, command, env, stage = bench.recipe(a,folder)
    require(plan["command"] == command and plan["env"] == env and
            plan["settings"] == config == (folder/"settings.toml").read_text(encoding="utf-8"),
            "changed environment, route or settings")
    bench.old.check_probe(folder, vars(a), report)
    text = (folder/"game.log").read_text(encoding="utf-8", errors="replace")
    evidence = bench.status(text,a,stage)
    require(all(report.get(k)==v for k,v in evidence.items()), "launch evidence mismatch")
    with (folder/"frames.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    result = analyze(text.splitlines(),a,rows,report["process_seconds"])
    return dict(schema="faceship.p41.bench.perf.v1",passed=True,options=vars(a),
                exe_sha256=plan["exe_sha256"],report_sha256=bench.build.digest(folder/"report.json"),**result)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("id")
    parser.add_argument("--out",type=Path)
    args = parser.parse_args(argv)
    result = verify(args.id)
    if args.out:
        dest = args.out.resolve()
        require(dest.parent.parent==bench.RUNS.resolve() and re.fullmatch(bench.launch.ID,dest.parent.name)
                and dest.suffix==".json", "choose runs/<new-id>/<name>.json")
        dest.parent.mkdir(exist_ok=False)
        with dest.open("x", encoding="utf-8") as f:
            json.dump(result,f,indent=2,allow_nan=False)
            f.write("\n")
        print(dest)
    for mode,r in result["stages"].items():
        print(mode, "audit" if result["options"]["audit"] else [round(m["wall_fps"],3) for m in r["trials"]])
    print(json.dumps(result["comparison"], allow_nan=False))


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError,AttributeError) as error:
        sys.exit(f"FAIL: {error}")
