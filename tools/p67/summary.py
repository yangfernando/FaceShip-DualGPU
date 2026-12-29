"""Aggregate four P6.7 frozen controls and the independent Cosmic Cove soak."""
import csv
import json
import io
import statistics
from pathlib import Path
import contextlib
import compare
import build

RUNS=build.ROOT/"runs"
OUT=RUNS/"p67-summary"
ROUTES=dict(sky=4000,hub=3600,cove=4200,lava=4200)
require=compare.require

def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))

def write(p,data):
    if p.exists():
        require(p.read_text(encoding="utf-8")==data,"existing summary differs")
    else:
        with p.open('x',encoding="utf-8",newline="") as out:
            out.write(data)

def controls(name,frame,manifest):
    folder=RUNS/("p67-"+name+"-fixed-03")
    plan=read(folder/"plan.json")
    report=read(folder/"report.json")
    a=plan["options"]
    require(plan["exe_sha256"]==manifest["exe"] and plan["build"]==manifest and
            (a["route"],a["frame"],a["width"],a["rate"],a["paths"],a["split"],a["warmup"],a["draws"])==
            (name,frame,3840,1,4,54,60,180) and a["variants"]==["as1","ac16","ao16"]
            and not a["motion"] and not a["profile_gpu"],"wrong frozen benchmark")
    expected=compare.driver.launch.p3.ROUTES[name]
    stage=expected[expected.index("--stage")+1]
    require(report["warp"]["requested"]==stage and report["warp"]["issued"]==[dict(
            stage=stage.split(':')[0],frame=2620)] and report["warp"]["selected"][0]["scenario"]==1,
            "stage not selected")
    with contextlib.redirect_stdout(io.StringIO()):
        compare.replay(folder.name)
    stored=read(folder/"comparison.json")
    b=stored["blocks"]
    # Confirm the target stage with the earlier witnessed geometry. Particle
    # effects can vary between launches; only same-process comparisons are paired.
    previous=next(r for r in read(RUNS/"p65-summary/performance.json")["runs"] if r["route"]==name)
    require(previous["scene_confirmed"] and previous["game_frame"]==frame,"missing reference scene")
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as stream:
        first=next(l for l in stream if l.startswith("[p4-trace] "))
    current=dict(t.split("=",1) for t in first.split()[1:])
    for label in ("records","draws","corners"):
        ref=previous["scene"][label]
        require(abs(int(current[label])-ref)<=max(2,ref*.02),"different geometry density")
    require(current["geometry"]==stored["scene"][0] and int(current["rows"])==2160,"wrong scene geometry")
    row=dict(route=name,frame=frame,records=int(stored["scene"][-1]),
             single_fps=b["single"]["median"],original_fps=b["as1"]["median"],
             compact_fps=b["ac16"]["median"],opaque_fps=b["ao16"]["median"],
             compact_speedup=b["ac16"]["vs_single"],opaque_speedup=b["ao16"]["vs_single"],
             compact_vs_original=b["ac16"]["vs_control"],opaque_vs_compact=b["ao16"]["median"]/b["ac16"]["median"],
             original_p95_ms=b["as1"]["intervals"]["p95_ms"],compact_p95_ms=b["ac16"]["intervals"]["p95_ms"],
             opaque_p95_ms=b["ao16"]["intervals"]["p95_ms"],opaque_p99_ms=b["ao16"]["intervals"]["p99_ms"])
    return dict(data=row,sha256=build.digest(folder/"comparison.json"),id=folder.name,scene=stored["scene"],original_geometry_match=stored["scene"][0]==previous["scene"]["geometry"])


def main():
    m=read(build.BUILD/"manifest.json")
    require(m["exe"]==build.digest(build.EXE) and m["pathtrace"]==m["p64_pathtrace"],"build mismatch")
    results=[controls(k,v,m) for k,v in ROUTES.items()]
    rows=[r["data"] for r in results]
    stages=[]
    for name in ("p65-cove-soak-01","p67-cove-soak-01","p67-cove-soak-03"):
        folder=RUNS/name
        f=folder/"stability.json"
        s=read(f)
        t=s["statistics"]
        w=t["first_180_seconds"]
        require(s["passed"] and w["complete"] and t["duration_seconds"]>=180
                and s["sha256"]["game.log"]==build.digest(folder/"game.log"),"incomplete soak")
        if name.endswith("-03"):
            require(s["executable"]==m["exe"] and s["lighting"]["opaque"]["enabled"]
                and s["pairing"]["enabled"] and s["pairing"]["prefetch_used"]>0,
                "incomplete optimization evidence")
        stages.append(dict(id=name,elapsed_s=t["duration_seconds"],logic_hz=w["logic"]["hz"],
            present_hz=w["present"]["hz"],fresh_trace_hz=w["traced_present"]["hz"],
            present_p95_ms=w["present"]["interval_us"]["p95"]/1000,
            present_p99_ms=w["present"]["interval_us"]["p99"]/1000,
            max_ms=w["present"]["interval_us"]["max"]/1000,counts=w["counts"],
            actual_presses=t["scripted_input"]["confirmed_presses"],sha256=build.digest(f)))
    OUT.mkdir(exist_ok=True)
    data=dict(exe=m["exe"],target=1.65,comparisons=results,
              passed_all=all(r["opaque_speedup"]>=1.65 for r in rows),soaks=stages,
              cove_logic_change_pct=(stages[-1]["logic_hz"]/stages[0]["logic_hz"]-1)*100)
    for row in rows:
        print(row["route"],"single/old/compact/opaque",*[round(row[k+"_fps"],3) for k in ("single","original","compact","opaque")],
              "P95",row["opaque_p95_ms"],"P99",row["opaque_p99_ms"],"speedup",round(row["opaque_speedup"],6))
    write(OUT/"summary.json",json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2)+"\n")
    output=io.StringIO()
    w=csv.DictWriter(output,fieldnames=rows[0].keys(),lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    write(OUT/"performance.csv","\ufeff"+output.getvalue())


if __name__=="__main__":
    main()
