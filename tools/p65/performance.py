"""Recheck one or more P6.4 frozen native runs without starting the game.

python -B tools/p65/performance.py p64-fixed-01 p65-cove-fixed-01 --out summary.json

Each map keeps its own single-GPU reference. Missing scene.json leaves the
result diagnostic. No FPS or speedup is pooled across different snapshots.
"""
import argparse
from bisect import bisect_right
import csv
import importlib.util
import json
import math
from pathlib import Path
import re
import statistics
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RUNS = ROOT / "runs"
P64 = HERE.parent / "p64"
TARGET = 1.65
ROUTES = {"sky", "cove", "lava", "hub"}


def load_compare():
    # compare.py imports sibling build.py and check.py by their short names.
    # Load them from P6.4 without contaminating an outer caller's imports.
    old_path = sys.path.copy()
    initial = {k:sys.modules.get(k) for k in ("build","check")}
    try:
        sys.path.insert(0,str(P64))
        for key in initial:
            sys.modules.pop(key,None)
        spec = importlib.util.spec_from_file_location("_p65_frozen",P64/"compare.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.driver.order = mod.order
        return mod
    finally:
        sys.path[:] = old_path
        for key, module in initial.items():
            if module is None:
                sys.modules.pop(key,None)
            else:
                sys.modules[key] = module


compare = load_compare()
perf = compare.driver.scan.perf
digest = compare.build.digest


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(file):
    def unique(items):
        require(len(items)==len(dict(items)),f"duplicate JSON key in {file.name}")
        return dict(items)
    return json.loads(file.read_text(encoding="utf-8-sig"),object_pairs_hook=unique)


def canonical(value):
    return json.dumps(value,allow_nan=False,sort_keys=True,separators=(",",":"))


def distribution(values):
    v = sorted(values)
    require(v and all(math.isfinite(x) and x >= 0 for x in v), "bad duration")
    return dict(median=statistics.median(v),p95=v[math.ceil(.95*len(v))-1],
                p99=v[math.ceil(.99*len(v))-1],maximum=v[-1])


def slowest_second(ends):
    """Full (t,t+1s] GPU completion windows, wholly within one timed block."""
    require(all(b>a for a,b in zip(ends,ends[1:])), "non-monotonic GPU completions")
    windows = [(bisect_right(ends,t+1_000_000)-i-1,i)
               for i,t in enumerate(ends) if t+1_000_000<=ends[-1]]
    if not windows:
        return None
    count,i = min(windows)
    return dict(completions=count,after_draw=i,offset_us=ends[i]-ends[0],windows=len(windows))


def proof(file, route, requested, frame, exe, log):
    if not file.exists():
        return None
    p = read(file)
    require(p["confirmed"] is True and p["route"] == route and p["frame"] == frame
            and p["stage"] in (requested.split(":")[0], requested)
            and p["exe_sha256"] == exe and p["log_sha256"] == log
            and isinstance(p["evidence"],str) and p["evidence"].strip(),
            "scene attestation does not match this run")
    return dict(sha256=digest(file),attestation=p)


def archive(folder, manifest):
    report, plan = (read(folder/n) for n in ("report.json","plan.json"))
    require(report["schema"]=="faceship.p64.frozen.v1" and report["passed"] is True
            and report["exit_code"]==0 and report["timeout"] is False
            and report["dual"] is True and report["audit"] is False, "failed benchmark")
    hashes = report["digests"]
    require(set(hashes)=={"devices.json","devices.status.json","devices.stderr.log","probe.json",
            "probe.status.json","probe.stderr.log","frames.csv","frames.csv.samples.csv",
            "frames.csv.game.csv","frames.csv.slow.csv","frames.csv.thread.csv","game.log",
            "plan.json","settings.toml","pipelines.bin"}, "missing benchmark files")
    for name,value in hashes.items():
        path = folder / name
        require(path.resolve().parent==folder and digest(path)==value,f"changed run file {name}")
    a = argparse.Namespace(**plan["options"])
    compare.validate(a)
    require(a.id==folder.name and a.route in ROUTES and (a.width,a.paths,a.rate)==(3840,4,1)
            and (a.warmup,a.draws,a.seed)==(60,180,1) and a.split != a.start,
            "expected native 4K, four paths, 60 warmup + 3 x 180 draws and distinct offsets")
    require(plan["build"]==manifest and plan["exe_sha256"]==manifest["exe"]
            and plan["input"]==dict(game_id="SB4E01",entry="0x80004050",dol_sha256=compare.driver.old.DOL),
            "different build or game")
    config, command, env, requested = compare.recipe(a,folder)
    require(plan["settings"]==config==(folder/"settings.toml").read_text(encoding="utf-8")
            and plan["command"]==command and plan["env"]==env, "different route, budget or settings")
    require(report["probe"]["devices"]==dict(compare.check.audit.DEVICES)
            and report["probe"]["verify"]["verify"] is True, "different devices or missing copy verification")
    probe = read(folder/"probe.json")
    devices = read(folder/"devices.json")["devices"]
    require(len(devices)==2 and {d["pci"]:d["uuid"] for d in devices}==report["probe"]["devices"]
            and all(d["host_import"] is True for d in devices)
            and [(probe[d],probe[d+"_uuid"]) for d in ("dst","src")]==compare.check.audit.DEVICES
            and probe["verify"] is True and probe["mode"]=="import"
            and len(probe["results"])==probe["frames"]==5
            and all(r["verified"] is True for r in probe["results"]), "incomplete physical copy preflight")
    log = (folder/"game.log").read_text(encoding="utf-8",errors="replace")
    for k,v in compare.driver.status(log,a,requested).items():
        require(v==report[k], f"changed report {k}")
    warp = report["warp"]
    require(warp["issued"][0]["frame"] + warp["selected"][0]["after"] < a.frame
            and all(line in log.split("[p41-begin]",1)[0] for line in warp["log"]),
            "selection not logged before frozen frame")
    evidence = proof(folder/"scene.json",a.route,requested,a.frame,manifest["exe"],hashes["game.log"])
    with (folder/"frames.csv").open(newline="",encoding="utf-8-sig") as file:
        rows = list(csv.DictReader(file))
    # Recompute the P6.4 comparison from raw evidence, without replay()'s
    # write to comparison.json. JSON normalizes counters and tuple keys.
    current = json.loads(json.dumps(compare.measure(log,a,rows),allow_nan=False))
    require(canonical(current)==canonical(read(folder/"comparison.json")),
            "stored comparison differs from reconstructed GPU results")
    return a, log, rows, current, warp, evidence, hashes


def records(text, tag):
    return [perf.fields(line) for line in text.splitlines() if line.startswith("["+tag+"] ")]


def transfer(scope, trace, a, dual, first=False):
    rows = records(scope,"p3-bridge")
    # The first warmup can retire the last live frames from the three
    # graphics slots. Do not mix those clocks into the fixed replay.
    start = trace[1,0]["trace_frame"]
    times = records(scope,"p3-timing")
    require(all(r["trace_frame"]>=start or (first and r["trace_frame"]>=start-3) for r in times),
            "stale timing outside startup drain")
    primary = [r for r in times if not r["worker"] and r["trace_frame"]>=start]
    clocks = {r["trace_frame"]:r for r in primary}
    splits = sorted(records(scope,"p2-split"), key=lambda r:r["trace_frame"])
    n = a.warmup+3*a.draws
    require(len(rows)==len(clocks)==len(primary)==n*int(dual) and len(splits)==n*int(not dual),
            "incorrect transfer or split count")
    result = []
    for j,r in enumerate(rows if dual else splits,1):
        t = trace[j,0]
        perf.expect(r,trace_frame=t["trace_frame"],game_frame=a.frame,width=3840,height=2160,
                    paths=4,rate=1,phase=0)
        if not dual:
            perf.expect(r,split=2160*a.split//100,worker=0,audit=0,slot=t["slot"],pci=t["pci"])
            for i,k in enumerate(("top_us","bottom_us")):
                elapsed = ((r[f"tick{i+1}"]-r[f"tick{i}"])%(1<<r["bits"]))*r["period_ns"]/1000
                require(elapsed>0 and abs(elapsed-r[k])<1e-5, "invalid split control timestamps")
            continue
        perf.expect(r,resources=t["resources"],bounces=4,reverse=0,segments=4,
                    primary_f=t["slot"],worker_f=trace[j,1]["slot"],slot=(t["trace_frame"]-1)%3)
        clk = clocks[t["trace_frame"]]
        perf.expect(clk,game_frame=a.frame,slot=t["slot"],pci=t["pci"],audit=0)
        tail = ((clk["tick2"]-clk["tick1"])%(1<<clk["bits"]))*clk["period_ns"]/1000
        require(abs(tail-clk["tail_us"])<1e-5 and r["bytes"]==3840*(2160-r["split"])*24
                and abs(r["ready_wait_us"]+r["consume_wait_us"]-r["host_wait_us"])<.00101
                and r["merge_submit_us"]>=r["ready_wait_us"], "inconsistent join or transfer")
        if j>a.warmup:
            result.append(dict(bytes=r["bytes"],worker_rows=2160-r["split"],primary_tail_us=tail,
                               **{k:r[k] for k in ("host_wait_us","ready_wait_us","consume_wait_us",
                                                  "merge_submit_us")}))
    if not result:
        return None
    return dict(total_bytes=sum(r["bytes"] for r in result),
                mean_bytes_per_draw=statistics.fmean(r["bytes"] for r in result),
                **{k:distribution(r[k] for r in result) for k in result[0]})


def block_data(rows, blocks, a, stored, controls):
    results = []
    for i,block in enumerate(blocks[1:]):
        first = block["first_row"]
        span = rows[first:first+a.draws]
        ends = [int(f["gpu_end_us"]) for f in span]
        duration = block["elapsed_ns"]
        require((int(span[-1]["end_us"])-int(span[0]["start_us"]))*1000<=block["wall_ns"]+10_000,
                "block wall duration shorter than frame log")
        fps = len(span)*1e9/duration
        require(fps == stored["fps"][i], "different block throughput")
        ratios = {f"vs_{k}":fps/controls[k]["fps"][i] for k in ("single","fixed","legacy")}
        results.append(dict(block=i+1,draws=len(span),elapsed_ns=duration,fps=fps,
                            completion_interval_ms=distribution((y-x)/1000 for x,y in zip(ends,ends[1:])),
                            slowest_second=slowest_second(ends),**ratios,
                            target_met=ratios["vs_single"]>=TARGET))
    return results


def stage_data(scope, a, index, mode, rows, first, serial, stored, controls):
    dual = mode != "single"
    opt = argparse.Namespace(**vars(a))
    opt.require_dual = dual
    identity, blocks, trace, gpu, _ = perf.parse_fixed(scope,opt)
    require((identity["width"],identity["rows"])==(3840,2160) and blocks[0]["first_row"]==first
            and trace[1,0]["trace_frame"]==serial, "replay discontinuity or non-4K trace")
    n = a.warmup+3*a.draws
    raster = int(rows[first-1]["draws"])
    require(raster>0, "empty raster scene")
    for seq,f in enumerate(rows[first:first+n],1):
        require(int(f["game_frame"])==a.frame and f["shown"]=="0" and not f["t"]
                and not f["upscale_us"] and int(f["present_us"])==0 and int(f["draws"])==raster
                and int(f["end_us"])>=int(f["start_us"])>=int(rows[first+seq-2]["end_us"]),
                f"not the same offscreen draw at {mode} seq {seq}")
        clock = gpu[seq,0]
        stop = int(f["gpu_end_us"])
        start = stop - int(f["gpu_us"])
        require(0 < start < stop and start-2 <= clock["tick0"]*clock["period_ns"]/1000
                <= clock["tick3"]*clock["period_ns"]/1000 <= stop+2, "wrong GPU frame interval")
    measured = rows[first+a.warmup:first+n]
    uploads = {k:sum(int(r[k]) for r in measured) for k in ("uploads","upload_bytes","hd_uploads","hd_bytes")}
    require(all(int(r[k])>=0 for r in measured for k in uploads), "negative upload count")
    groups = block_data(rows,blocks,a,stored,controls)
    worst = min((dict(block=g["block"],**g["slowest_second"])
                 for g in groups if g["slowest_second"]),key=lambda x:x["completions"],default=None)
    output = dict(stored,groups=groups,slowest_second=worst,raster_draws=raster,
                  uploads=uploads,gpu_frame_us=distribution(int(r["gpu_us"]) for r in measured),
                  renderer_wait_us=distribution(int(r["wait_us"]) for r in measured),
                  transport=transfer(scope,trace,a,dual,index==0))
    return identity, output


def evaluate_one(name, manifest):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name), "invalid run ID")
    folder = (RUNS/name).resolve()
    require(folder.parent==RUNS.resolve(), "outside runs")
    a, log, rows, comparison, warp, evidence, hashes = archive(folder,manifest)
    n = a.warmup + 3*a.draws
    parts = log.split("[p64-stage] ")
    first = len(rows)-5*n
    require(first>0 and rows[first-1]["shown"]=="1" and int(rows[first-1]["game_frame"])==a.frame,
            "no displayed game frame immediately before replay")
    live = records(parts[0],"p3-bridge")[-1]
    perf.expect(live,game_frame=a.frame,width=3840,height=2160,paths=4,bounces=4,rate=1,phase=0)
    require(parts[0].count(f"[p41-begin] game_frame={a.frame} stages=5\n")==1
            and parts[-1].count(f"[p41-complete] game_frame={a.frame} stages=5\n")==1,
            "missing replay boundary")
    controls = comparison["blocks"]
    stages = {}
    scene = None
    for i,(cut,mode) in enumerate(compare.order(a)):
        part = parts[i+1]
        scope, end = part.split("[p41-stage-end] ")
        dual = int(mode!="single")
        require(end.splitlines()[0]==f"index={i} mode={dual*2} dual={dual} split={cut} first_row={first+i*n} draws={n}",
                "stage end mismatch")
        identity, stages[mode] = stage_data(scope,a,i,mode,rows,first+i*n,
                                            live["trace_frame"]+1+i*n,controls[mode],controls)
        if scene is None:
            scene = identity
        require(identity==scene and live["resources"]==identity["resources"],
                "frozen work differs across controls or from live draw")
    choice = stages["adaptive"]
    changes = {}
    for mode in ("fixed","legacy","offset"):
        ref = stages[mode]
        t,r = choice["transport"],ref["transport"]
        changes[mode] = dict(fps_percent=100*(choice["median"]/ref["median"]-1),
            p99_ms=choice["intervals"]["p99_ms"]-ref["intervals"]["p99_ms"],
            worker_bytes_per_draw=t["mean_bytes_per_draw"]-r["mean_bytes_per_draw"],
            host_wait_us=t["host_wait_us"]["median"]-r["host_wait_us"]["median"],
            primary_tail_us=t["primary_tail_us"]["median"]-r["primary_tail_us"]["median"])
    require(comparison["target"]==TARGET and comparison["passed_target"]==
            (choice["median"]/stages["single"]["median"]>=TARGET), "incorrect performance threshold")
    return dict(id=name,route=a.route,game_frame=a.frame,warp=warp,scene=scene,
                evidence=evidence,scene_confirmed=evidence is not None,order=comparison["order"],
                modes=stages,adaptive_minus_control=changes,speedup=choice["vs_single"],target_met=choice["target_met"],
                all_three_groups_met=all(g["target_met"] for g in choice["groups"]),
                accepted=evidence is not None and choice["target_met"],
                digests={**{k:hashes[k] for k in ("plan.json","game.log","frames.csv","settings.toml")},
                         **{k:digest(folder/k) for k in ("report.json","comparison.json")}})


def aggregate(results, manifest):
    require(results and len({r["id"] for r in results})==len(results), "empty or duplicate run IDs")
    owners = {}
    for r in results:
        key = (r["scene"]["geometry"], r["scene"]["signature"])
        require(owners.setdefault(key,r["route"])==r["route"],"same snapshot attributed to multiple maps")
    routes = {r["route"] for r in results}
    require(routes<=ROUTES, "unexpected route")
    return dict(schema="faceship.p65.performance.v1",target=TARGET,
                exe_sha256=manifest["exe"],commit=manifest["commit"],shader_sha256=manifest["pathtrace"],
                methodology=dict(trace_size=[3840,2160],offscreen_output=[1920,1080],rate=1,
                                 paths=4,bounces=4,frame_generation=False,upscale=False,
                                 warmup=60,groups=3,draws_per_group=180,
                                 primary="adaptive median FPS divided by same-snapshot single split median FPS",
                                 group_ratios="same-numbered block of each control, diagnostic only",
                                 interval="GPU completion intervals within each block, nearest rank",
                                 slowest_second="fewest completions in (t,t+1s] from a completion inside a block",
                                 wait="merge_submit_us includes ready_wait_us. CPU waits overlap GPU work.",
                                 uploads="frames.csv uploads and HD uploads are separate from transport bytes"),
                missing_routes=sorted(ROUTES-routes),
                unconfirmed=[r["id"] for r in results if not r["scene_confirmed"]],
                below_target=[r["id"] for r in results if not r["target_met"]],
                all_supplied_accepted=all(r["accepted"] for r in results),
                four_routes_passed=routes==ROUTES and all(r["accepted"] for r in results),runs=results)


def evaluate(ids):
    manifest = read(compare.build.BUILD/"manifest.json")
    require(manifest["commit"]==compare.build.COMMIT and manifest["stable_emitters"] is True
            and manifest["exe"]==digest(compare.build.EXE), "P6.4 executable and manifest mismatch")
    return aggregate([evaluate_one(name,manifest) for name in ids],manifest)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--out",type=Path,help="new JSON output, defaults to stdout")
    parser.add_argument("--require-pass",action="store_true",help="fail unless all four maps are verified at 1.65x")
    args = parser.parse_args(argv)
    result = evaluate(args.ids)
    text = json.dumps(result,indent=2,ensure_ascii=False,allow_nan=False)
    if args.out:
        with args.out.open("x",encoding="utf-8") as file:
            file.write(text+"\n")
    else:
        print(text)
    return int(args.require_pass and not result["four_routes_passed"])


if __name__=="__main__":
    raise SystemExit(main())
