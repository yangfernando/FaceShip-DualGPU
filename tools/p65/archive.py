"""Assemble signed-off P6.5 measurements without re-running a game."""
from pathlib import Path
import argparse
import csv
import hashlib
import io
import json
import statistics
import math

ROOT=Path(__file__).resolve().parents[2]
RUNS=ROOT/'runs'
OUT=RUNS/'p65-summary'
NAMES={"sky":"第一关","hub":"飞船枢纽","cove":"水景","lava":"熔岩"}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def record(path,text):
    if path.exists():
        require(path.read_text(encoding="utf-8")==text, f"saved output differs: {path}")
    else:
        with path.open("x", encoding="utf-8",newline="") as f:
            f.write(text)


def save(path,data):
    record(path,json.dumps(data,indent=2,ensure_ascii=False,allow_nan=False)+"\n")


def sensors(folder,start_us):
    """Sampled board totals are not the application's private allocations."""
    meta=load(folder/"monitor.json")
    require(meta['mode']=='soak' and meta['witness'] and meta['end_witness'],"missing monitor evidence")
    rows={0:[],1:[]}
    with (folder/"sensors.csv").open(newline="",encoding="utf-8-sig") as file:
        for r in csv.DictReader(file):
            dt=(int(r["us"])-start_us)/1e6
            if dt<0 or dt>=180: continue
            card=int(r["gpu"])
            require(r['pci'].endswith(("01:00.0","03:00.0")[card]),"unexpected GPU")
            sample={k:float(r[k]) for k in ("memory_mib","busy_pct","temp_c","watts")}
            require(all(math.isfinite(x) and x>=0 for x in sample.values()),"bad telemetry")
            require(not rows[card] or dt>rows[card][-1]["t"],"nonmonotonic sensors")
            rows[card].append(dict(sample,t=dt))
    out=dict(errors=meta["errors"],source="nvidia-smi; all processes on each board",
             sha256=sha(folder/"sensors.csv"))
    for card,data in rows.items():
        require(len(data)>=30 and data[0]["t"]<12 and data[-1]["t"]>168, "too little sensor coverage")
        memory=[r["memory_mib"] for r in data]
        first=statistics.median(r["memory_mib"] for r in data if r["t"]<30)
        last=statistics.median(r["memory_mib"] for r in data if r["t"]>=150)
        out[("primary","worker")[card]]=dict(samples=len(data),peak_mib=max(memory),
            start30_median_mib=first,end30_median_mib=last,change_mib=last-first,
            busy_mean_pct=round(statistics.fmean(r["busy_pct"] for r in data),2),
            temp_max_c=max(r["temp_c"] for r in data),power_peak_w=max(r["watts"] for r in data))
    return out


def one(perf,row,folder):
    route=row["route"]
    raw=RUNS/("p64-sky-01" if route=="sky" else f"p65-{route}-raw-01")
    q=load(raw/"quality.json")
    st=load(folder/"stability.json")
    require(st["route"]==q["route"]==route and q["scene_confirmed"] and row["scene_confirmed"],
            "scene identity mismatch")
    require(st["executable"]==perf["exe_sha256"]==q["exe_sha256"],"different executable")
    require(st["required_seconds"]==180 and st["scene"]["confirmed"] and
            st["scene"]["end_confirmed"],"missing entry or exit witness")
    for f,h in st["sha256"].items():
        require(sha(folder/f)==h,f"modified {f}")
    for f,h in row["digests"].items():
        require(sha(RUNS/row["id"]/f)==h,f"modified frozen {f}")
    require(sha(raw/"game.log")==q["log_sha256"] and sha(raw/"plan.json")==q["plan_sha256"]
            and sha(raw/"report.json")==q["report_sha256"] and sha(raw/"frames.csv")==q["frames_sha256"],
            "different quality evidence")
    stats=st["statistics"]
    span=stats["first_180_seconds"]
    require(span["complete"] and stats["duration_seconds"]>=180,"short in-stage test")
    first=stats["present"]["start_us"]
    devices=sensors(folder,first)
    m=row["modes"]
    a=m["adaptive"]
    p=span["present"]
    threshold=p["gaps_at_least_us"]
    def rate(variant):
        return round(m[variant]["median"],4)
    flat=dict(route=route,name=NAMES[route],frame=row["game_frame"],single_fps=rate("single"),
              fixed_fps=rate("fixed"),legacy_fps=rate("legacy"),offset_fps=rate("offset"),
              adaptive_fps=rate("adaptive"),speedup=round(row["speedup"],6),
              target=perf["target"],target_met=row["target_met"],p50_ms=a["intervals"]["median_ms"],
              p95_ms=a["intervals"]["p95_ms"],p99_ms=a["intervals"]["p99_ms"],
              worst_s_completions=a["slowest_second"]["completions"],
              bytes_per_draw=a["transport"]["mean_bytes_per_draw"],quality_passed=q["passed"],
              stage_pairs=q["scene_pairs"],total_pairs=q["checked_pairs"],differences=q["changed"],seam=q["seam"],
              soak_passed=st["passed"],measured_s=stats["duration_seconds"],window_s=180,
              logic_hz=span["logic"]["hz"],present_hz=p["hz"],traced_present_hz=span["traced_present"]["hz"],
              presentation_p95_ms=p["interval_us"]["p95"]/1000,presentation_p99_ms=p["interval_us"]["p99"]/1000,
              max_gap_ms=p["interval_us"]["max"]/1000,gaps_50ms=threshold.get("50000",0),
              gaps_100ms=threshold.get("100000",0),gaps_1s=threshold.get("1000000",0),
              button_receipts=stats["scripted_input"]["confirmed_presses"])
    for kind in ("primary","worker"):
        for key in ("peak_mib","change_mib","busy_mean_pct","temp_max_c"):
            flat[kind+"_"+key]=devices[kind][key]
    return dict(summary=flat,boards=devices,reasons=st["reasons"],
                run_ids=dict(frozen=row["id"],quality=q["id"],soak=folder.name),
                sha256=dict(quality=sha(raw/"quality.json"),stability=sha(folder/"stability.json"),
                            frozen=sha(RUNS/row["id"]/"comparison.json")))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+",help="completed soak IDs")
    parser.add_argument("--save",action="store_true",help="seal all four routes")
    args=parser.parse_args()
    perf=load(OUT/"performance.json")
    require(not perf["missing_routes"] and not perf["unconfirmed"] and perf["target"]==1.65,
            "unexpected performance set")
    require(sha(ROOT/"build/p64/target/release/sb4-game.exe")==perf["exe_sha256"],"different binary")
    results={}
    for name in args.ids:
        folder=(RUNS/name).resolve()
        require(folder.name==name and folder.parent==RUNS,"invalid run")
        route=load(folder/"plan.json")["options"]["route"]
        require(route not in results and route in NAMES, "unexpected or duplicate route")
        entry=one(perf,next(r for r in perf["runs"] if r["route"]==route),folder)
        results[route]=entry
        print(json.dumps(entry["summary"],ensure_ascii=False))
    if args.save:
        require(set(results)==set(NAMES),"all four routes required")
        records=[results[k]["summary"] for k in NAMES]
        save(OUT/"summary.json",dict(schema="faceship.p65.summary.v1",target=perf["target"],
             exe_sha256=perf["exe_sha256"],performance_sha256=sha(OUT/"performance.json"),
             performance_passed=perf["four_routes_passed"],
             quality_passed=all(t["quality_passed"] for t in records),
             stability_passed=all(t["soak_passed"] for t in records),routes=results))
        buf=io.StringIO(newline="")
        writer=csv.DictWriter(buf,fieldnames=list(records[0]),lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
        record(OUT/"summary.csv","\ufeff"+buf.getvalue())

if __name__=="__main__":
    main()
