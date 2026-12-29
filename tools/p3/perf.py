"""Offline paired P3 windows. Repeat --full, --split, --dual in matching trial order.

python -B tools/p3/perf.py --full F --split S --dual D --start 3800 --end 4799 --out runs/paired-01/perf.json
"""
import argparse
from bisect import bisect_right
import csv
import json
import math
from pathlib import Path
import re
import statistics
import sys

import dispatch_check
from build import BUILD, COMMIT, EXE, ROOT, digest
from run import ROUTES, baseline, probe, transport


RUNS = ROOT / "runs"
CARDS = {"01:00.0": "d0f51a41a2a7e01d0adb68bdf0545829",
         "03:00.0": "add2d63fe1730773e0da7805d10d706e"}
DOL = "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281"
MODES = ("full", "split", "dual")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def stats(values, divisor=1000):
    v = sorted(x/divisor for x in values)
    require(v and all(math.isfinite(x) and x >= 0 for x in v), "invalid or absent samples")
    return dict(n=len(v), mean=statistics.fmean(v), max=v[-1],
                **{f"p{q}": v[(len(v)*q-1)//100] for q in (50, 95, 99)})


def rolling(rows):
    """Count end timestamps in (t,t+1s], sliding across all fully covered windows."""
    starts = rows[0]["start_us"]
    ends = [r["end_us"] for r in rows]
    latest = ends[-1] - 1_000_000
    require(latest >= starts, "window shorter than one wall-clock second")
    # A decrease is only possible when a completion leaves the left side.
    n, t, i = min((bisect_right(ends, t+1_000_000)-bisect_right(ends,t), t, bisect_right(ends,t))
                  for t in (starts, *ends) if t <= latest)
    return dict(frames=n, offset_us=t-starts,
                first=rows[i]["game_frame"] if n else None,
                last=rows[i+n-1]["game_frame"] if n else None)


def validate_options(mode, opts):
    require(opts["route"] in ROUTES and opts["width"] in (1280,1920,3840)
            and opts["rate"] in (1,2) and opts["paths"] in (1,2,4), "unsupported route or budget")
    require(opts["stale"] is None and opts["frames"] is None
            and all(opts[k] is False for k in ("interpolate","images","fail_probe","reverse")),
            "interpolation, audit, injection, and reversed display GPU are excluded")
    require(opts["dual"] is (mode=="dual") and opts["dual"] == (opts["require_dual"] or opts["mgpu"])
            and not (opts["dual"] and opts["single"]) and (not opts["flip"] or opts["dual"]),
            "wrong execution mode")
    require((opts["split"]==0 if mode=="full" else 1<=opts["split"]<=99), "unexpected split")


def recipe(folder, plan):
    opts = plan["options"]
    width = opts["width"]
    expected = baseline.settings(4, width).replace("frame_interpolation = true","frame_interpolation = false")
    require(expected == plan["settings"] == (folder/"settings.toml").read_text(encoding="utf-8"),
            "settings differ from the scripted, non-interpolated profile")
    argv = [folder.name, "--disc",str(ROOT/"inputs/DATA"),"--game",str(EXE),"--mode","timing",
            "--width",str(width),"--seconds",str(opts["seconds"]),"--rate",str(opts["rate"]),
            "--paths",str(opts["paths"])]
    if opts["route"] != "title":
        argv.extend(["--new-file","--stage-anywhere",*ROUTES[opts["route"]]])
    script = baseline.parse_args(argv)
    command, env = baseline.launch_args(script, folder)
    env["SB4_P2_SPLIT"] = str(opts["split"])
    if opts["dual"]:
        env.update(SB4_P2_MIRROR="1", SB4_P3="1")
        if opts["flip"]:
            env["SB4_P3_FLIP"]="1"
    require(plan["command"]==command and plan["env"]==env, "command, route or environment drift")
    return script.stage


def check_probe(folder, opts, report):
    case = dict(src="03:00.0",dst="01:00.0",width=opts["width"],height=opts["width"]*9//16,
                rate=opts["rate"],frames=5,warmup=1,mode="import",segments=4,delay_ms=0,verify=True)
    devices = transport.inventory(transport.read_result(folder,"devices",["--list"]),True)
    require(all(devices.get(pci)==uid for pci,uid in CARDS.items()), "probe UUID differs")
    result = transport.read_result(folder,"probe",transport.cli(case))
    require(report["probe"]==dict(binary=digest(probe),devices=devices,
                                   verify=transport.validate(result,case,devices)), "preflight mismatch")


def check_devices(text, dual):
    found = re.findall(r"^\[p2-device\] worker=(true|false) pci=(\S+) uuid=(\S+) luid=([0-9a-f]{16}) "
                       r"family=\d+ mirror=(true|false)$", text,re.M)
    roles = [("true","03:00.0"),("false","01:00.0")] if dual else [("false","01:00.0")]
    require(len(found)==len(roles) and len({f[3] for f in found})==len(found), "missing or repeated LUID")
    for (worker,pci,uuid,_,mirror),(role,address) in zip(found,roles):
        require((worker,pci,uuid,mirror)==(role,address,CARDS[address],str(dual).lower()),
                "GPU identity mismatch")
    if dual:
        require("[p3-ready] primary=01:00.0 worker=03:00.0 reverse=false" in text
                and "worker_surface=false worker_swapchain=false" in text
                and "staging=separate" in text, "missing mirror device proof")
        require(re.findall(r"^\[p3-detach\].*$", text, re.M)==[
            "[p3-detach] reason=normal role=primary pci=01:00.0 drained=true",
            "[p3-detach] reason=normal role=worker pci=03:00.0 drained=true"],
            "expected complete two-device shutdown")
    else:
        require("[p3-" not in text and "[p2-mirror]" not in text, "dual evidence in single run")


def split_samples(log, opts):
    results = {}
    props = None
    keys = "trace_frame slot worker pci width height rate phase split audit top_us bottom_us bits period_ns tick0 tick1 tick2 game_frame paths".split()
    for line in log.splitlines():
        if not line.startswith("[p2-split] "):
            continue
        parts = line.split()[1:]
        fields = dict(p.split("=",1) for p in parts)
        require(len(parts)==len(keys) and set(fields)==set(keys), "invalid P2 timing fields")
        row = {k:int(fields[k]) for k in keys if k not in ("pci","top_us","bottom_us","period_ns")}
        serial, h, rate = row["trace_frame"], row["height"], opts["rate"]
        require(fields["pci"]=="01:00.0" and row["worker"]==row["audit"]==0 and 0<=row["slot"]<3
                and row["width"]==opts["width"]//rate and 2<=h<=math.ceil(opts["width"]*9*528/(16*456*rate))
                and row["split"]==min(h-1,max(1,h*opts["split"]//100)), "P2 partition or device mismatch")
        require(serial not in results and row["rate"]==rate and row["paths"]==opts["paths"]
                and row["phase"]==((0,3,1,2)[serial%4] if rate==2 else 0), "P2 duplicate, rate or phase mismatch")
        row.update(period_ns=float(fields["period_ns"]),local_us=float(fields["top_us"]),tail_us=float(fields["bottom_us"]))
        current=dispatch_check.intervals(row)
        require(props in (None,current) and row["tail_us"]>0, "P2 clock or bottom band mismatch")
        props=current
        results[serial] = dict(game_frame=row["game_frame"],trace_frame=serial,trace_height=h,
                               phase=row["phase"],top_us=row["local_us"],bottom_us=row["tail_us"])
    require(results and sorted(results)==list(range(1,len(results)+1)), "missing P2 split timestamp")
    return [results[i] for i in sorted(results)]


def read_rows(path):
    keys="game_frame shown blended start_us end_us gpu_us cpu_us wait_us present_us image_wait_us draws".split()
    rows=[]
    with path.open(encoding="utf-8-sig",newline="") as stream:
        for item in csv.DictReader(stream):
            row={k:int(item[k]) if item[k] or k not in ("gpu_us","image_wait_us") else None for k in keys}
            require(item["t"]=="" and row["shown"] in (0,1) and row["blended"] in (0,1)
                    and all(v is None or v>=0 for v in row.values()) and row["end_us"]>=row["start_us"],
                    "invalid frame fields or interpolated draw")
            require(not rows or all(row[k]>=rows[-1][k] for k in ("game_frame","start_us","end_us")),
                    "frame sequence went backwards")
            rows.append(row)
    require(rows, "empty frames.csv")
    return rows

def inspect(mode, name, manifest):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name), "invalid run ID")
    folder=(RUNS/name).resolve()
    require(folder.parent==RUNS.resolve(), "outside runs folder")
    plan, report = read(folder/"plan.json"), read(folder/"report.json")
    opts = plan["options"]
    validate_options(mode,opts)
    dual = mode=="dual"
    require(opts["id"]==name and plan["dual"] is dual and report["dual"] is dual
            and plan["fallback"] is None and report["fallback"] is None
            and report["passed"] is True and report["mode"]=="timing", "wrong plan, fallback or failed run")
    require(plan["build"]==manifest and plan["exe_sha256"]==manifest["exe"]
            and plan["input"]==dict(game_id="SB4E01",entry="0x80004050",dol_sha256=DOL), "build or input mismatch")
    require(not (folder/"images").exists() and not (folder/"gpu-monitor.json").exists()
            and not (folder/"gpu-engine.csv").exists()
            and (not (folder/"p2").exists() or not any((folder/"p2").iterdir())),
            "capture or monitoring present")
    stage = recipe(folder,plan)
    text = (folder/"game.log").read_text(encoding="utf-8",errors="replace")
    faults = ("[crash]", "[p3-error]", "[p2-error]", "[p2-split-error]", "[p2-readback]",
              "[p3-inject]", "P2 mismatch", "device lost", "VK_ERROR_DEVICE_LOST", "panicked at")
    require(not any(fault in text for fault in faults), "error or audit markers in game.log")
    baseline.verify_stop(report["exit_code"], text)
    evidence = baseline.trace_report(text)
    baseline.verify_renderer(evidence, opts["width"])
    require(all(report.get(k)==v for k,v in evidence.items()) and
            any(t["bounce"]>0 for t in evidence["timer_blocks_ms"]), "PT report or timing block mismatch")
    require(f"[render] frame log written to {folder/'frames.csv'}" in text, "missing frame log marker")
    warps = baseline.warp_report(text,stage)
    require(report["warp"]==warps, "warp report mismatch")
    if stage:
        target, sequence = stage.split(":")
        scenario, when = map(int,sequence.split("@f"))
        require(warps["issued"]==[dict(stage=target,frame=when)] and
                len(warps["selected"])==1 and warps["selected"][0]["scenario"]==scenario, "route mismatch")
    check_devices(text,dual)
    renderers = evidence["vulkan"]
    require(len(renderers)==1+dual and (not dual or renderers[0]["present"]=="None")
            and renderers[-1]["present"] in ("Some(MAILBOX)","Some(IMMEDIATE)"), "presentation mismatch")
    frames = read_rows(folder/"frames.csv")
    require(report["window"]==baseline.summarize_rows(folder/"frames.csv",0), "frames.csv and report disagree")
    details = None
    if dual:
        check_probe(folder,opts,report)
        summary, details = dispatch_check.verify(text,opts)
        require(re.findall(r"^\[p2-mirror\] complete.*$",text,re.M)==[
                    f"[p2-mirror] complete draws={len(frames)} traces={len(details)}"]
                and summary["audited"]==0, "missing complete mirror or unexpected audit")
    elif mode=="split":
        details = split_samples(text,opts)
    else:
        require("[p2-split]" not in text, "full run has split dispatches")
    files = ("plan.json","report.json","game.log","frames.csv","settings.toml")
    if dual:
        files += ("probe.json","devices.json","probe.status.json","devices.status.json")
    identity = {k:opts[k] for k in ("route","width","paths","rate")}
    identity.update(renderer=renderers[-1], warp_issued=warps["issued"], warp_selected=warps["selected"])
    meta = dict(id=name,mode=mode,split=opts["split"],flip=opts["flip"],seconds=opts["seconds"],
                timer_samples_min=evidence["completed_timer_samples_min"],frames=len(frames),
                trace_samples=None if details is None else len(details),sha256={p:digest(folder/p) for p in files})
    audit=folder/"p3-check.json"
    if audit.exists():
        verified=read(audit)
        require(verified["passed"] is True and verified["dual"] is dual and not verified["readbacks"]
                and verified["exe_sha256"]==plan["exe_sha256"] and verified["fallback"] is None
                and verified["digests"]=={k:meta["sha256"][k] for k in files[:4]},
                "archived verification digest or status mismatch")
        meta["sha256"][audit.name]=digest(audit)
    return identity,meta,frames,details


def select(rows,start,end):
    selected=[r for r in rows if start<=r["game_frame"]<=end]
    require([r["game_frame"] for r in selected]==list(range(start,end+1)),
            f"missing, unordered or duplicate game frames in {start}..{end}")
    return selected


def window(mode,frames,details,start,end):
    shown=select(frames,start,end)
    require(all(r["shown"]==1 and (r["gpu_us"] or 0)>0 and r["image_wait_us"] is not None
                for r in shown),"missing shown frame or GPU measurement")
    elapsed=shown[-1]["end_us"]-shown[0]["start_us"]
    require(elapsed>=1_000_000,"need a full second of wall-clock data")
    n=len(shown)
    metrics={f"{k}_ms":stats(r[f"{k}_us"] for r in shown)
             for k in ("gpu","cpu","wait","present","image_wait")}
    intervals=[b["end_us"]-a["end_us"] for a,b in zip(shown,shown[1:])]
    require(min(intervals)>0,"non-increasing frame completions")
    result=dict(n=n,first=start,last=end,seconds=elapsed/1e6,shown_per_second=n*1e6/elapsed,
                wall_ms_per_frame=elapsed/n/1000,completion_interval_ms=stats(intervals),
                worst_second=rolling(shown),draws=sum(r["draws"] for r in shown),
                blended_records=sum(r["blended"] for r in shown),**metrics)
    if details is not None:
        draws=select(details,start,end)
        require(all(b["trace_frame"]==a["trace_frame"]+1 for a,b in zip(draws,draws[1:])),
                "noncontiguous trace sequence")
        result["trace_range"]=[draws[0]["trace_frame"],draws[-1]["trace_frame"]]
        result["trace_height_range"]=[min(r["trace_height"] for r in draws),max(r["trace_height"] for r in draws)]
        result["first_phase"]=draws[0]["phase"]
        fields=("top","bottom") if mode=="split" else (
            "local","tail","worker","worker_tail","host_wait","ready_wait","consume_wait","merge_submit")
        for field in fields:
            result[field+"_ms"]=stats(r[field+"_us"] for r in draws)
        if mode=="dual":
            result["transfer_bytes"]=dict(total=sum(r["bytes"] for r in draws),
                                         per_frame=stats((r["bytes"] for r in draws),1))
            result["payload_GBps"]=result["transfer_bytes"]["total"]/elapsed/1000
            result["segments"]=sum(r["segments"] for r in draws)
    return result


def compare(results):
    pairs={}
    for i,base in enumerate(MODES):
        if base not in results:
            continue
        for other in MODES[i+1:]:
            if other not in results:
                continue
            a,b=results[base],results[other]
            pairs[other+"_vs_"+base]=dict(
                wall_speedup=b["shown_per_second"]/a["shown_per_second"],
                primary_gpu_ratio=a["gpu_ms"]["mean"]/b["gpu_ms"]["mean"],
                gpu_p95_ratio=a["gpu_ms"]["p95"]/b["gpu_ms"]["p95"],
                primary_gpu_saved_ms=a["gpu_ms"]["mean"]-b["gpu_ms"]["mean"],
                wall_saved_ms=a["wall_ms_per_frame"]-b["wall_ms_per_frame"],
                draw_delta=b["draws"]-a["draws"])
    return pairs


def summarize(rounds):
    return {pair:{metric:statistics.median(r["pairs"][pair][metric] for r in rounds)
                  for metric in fields} for pair,fields in rounds[0]["pairs"].items()}


def evaluate(groups,spans):
    require(len(groups)>=2 and set(groups).issubset(MODES), "need at least two modes")
    n=len(next(iter(groups.values())))
    require(n>0 and all(len(ids)==n for ids in groups.values()), "unpaired rounds")
    ids=[name for names in groups.values() for name in names]
    require(len(set(ids))==len(ids), "a run cannot be reused")
    manifest = read(BUILD/"manifest.json")
    require(manifest["commit"]==COMMIT and manifest["stable_emitters"] is True
            and manifest["exe"]==digest(EXE), "P3 executable or revision mismatch")
    windows=[dict(start=lo,end=hi,rounds=[]) for lo,hi in spans]
    meta={}
    identity=None
    configs={}
    for i in range(n):
        by_mode={}
        for mode,names in groups.items():
            name=names[i]
            try:
                current,record,frames,details=inspect(mode,name,manifest)
            except (OSError,ValueError,TypeError,KeyError,IndexError) as exc:
                raise ValueError(f"{name}: {exc}") from exc
            require(identity in (None,current), f"{name}: inconsistent route, stage, presentation or sample budget")
            identity=current
            meta[name]=record
            setting=(record["split"],record["flip"])
            require(configs.setdefault(mode,setting)==setting, f"{name}: unpaired split settings")
            by_mode[mode]=(frames,details)
        if "split" in groups and "dual" in groups:
            require(configs["split"][0]==configs["dual"][0],"different split ratios")
        for entry in windows:
            start,end=entry["start"],entry["end"]
            results={}
            for mode,(frames,details) in by_mode.items():
                name=groups[mode][i]
                try:
                    results[mode]=dict(id=name,**window(mode,frames,details,start,end))
                except (ValueError,TypeError,KeyError) as exc:
                    raise ValueError(f"{name}: {exc}") from exc
            if "split" in results and "dual" in results:
                bands=select(by_mode["split"][1],start,end)
                dual=select(by_mode["dual"][1],start,end)
                require(all(s["trace_height"]==d["trace_height"] for s,d in zip(bands,dual)),
                        "different active rows at matching game frames")
            entry["rounds"].append(dict(round=i+1,runs=results,pairs=compare(results)))
    for entry in windows:
        entry["paired_median"]=summarize(entry["rounds"])
    return dict(schema="faceship.p3.perf.v1",commit=COMMIT,exe_sha256=manifest["exe"],
                config=identity,round_count=n,runs=meta,windows=windows,notes=[
                    "wall_speedup uses shown completions per wall second, including game pacing. Above 1 means faster.",
                    "primary_gpu_ratio uses primary-only elapsed GPU time. The worker may start earlier. It is not end-to-end speedup.",
                    "worst_second counts end_us completions in the slowest fully covered sliding wall-clock second.",
                    "local/worker measure bounce band spans. Worker local includes earlier export segments. Tail ends in the continuation.",
                    "merge_submit includes ready_wait. host_wait includes ready_wait and consume_wait. They overlap other work.",
                    "Full dispatch has 240-sample PT blocks only. Full-mode trace cadence and phase cannot be proven per draw.",
                    "blended may mark the previous transforms for motion vectors. The interpolation coefficient t must be empty.",
                    "Matching game IDs do not prove identical scene contents. Inspect draw_delta, trace ranges and phase separately."])


def parse(argv):
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    for mode in MODES:
        p.add_argument("--"+mode,nargs="+",action="extend",metavar="ID")
    p.add_argument("--start",type=int,action="append",required=True)
    p.add_argument("--end",type=int,action="append",required=True)
    p.add_argument("--count",type=int,default=1000)
    p.add_argument("--out",type=Path,required=True)
    return p.parse_args(argv)


def main(argv):
    a=parse(argv)
    groups={m:getattr(a,m) for m in MODES if getattr(a,m)}
    require(len(a.start)==len(a.end), "pair every --start and --end")
    spans=list(zip(a.start,a.end))
    require(a.count>0 and all(0<lo<=hi and hi-lo+1==a.count for lo,hi in spans),
            "inclusive window size must match --count (default 1000)")
    out=a.out.resolve()
    require(out.parent.parent==RUNS.resolve() and out.name=="perf.json" and not out.parent.exists(),
            "choose runs/<new-id>/perf.json")
    result=evaluate(groups,spans)
    out.parent.mkdir()
    with out.open("x",encoding="utf-8") as file:
        json.dump(result,file,ensure_ascii=False,indent=2,allow_nan=False)
        file.write("\n")
    for w in result["windows"]:
        print(w["start"],w["end"],json.dumps(w["paired_median"],ensure_ascii=False))
    print(out)


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,KeyError,IndexError,TypeError,ValueError,OverflowError) as exc:
        sys.exit(f"FAIL: {exc}")

