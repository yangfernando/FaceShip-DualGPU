"""Aggregate four P6.8 frozen controls and the independent Cosmic Cove soak."""
import csv
import json
import io
import statistics
from pathlib import Path
import contextlib
import compare
import build

RUNS=build.ROOT/"runs"
OUT=RUNS/"p68-summary"
ROUTES=dict(sky=4000,hub=3600,cove=4200,lava=4200)
require=compare.require
REV='02'

def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))

def write(p,data):
    if p.exists():
        require(p.read_text(encoding="utf-8")==data,"existing summary differs")
    else:
        with p.open('x',encoding="utf-8",newline="") as out:
            out.write(data)

def controls(name,frame,manifest):
    folder=RUNS/("p68-"+name+"-fixed-"+REV)
    plan=read(folder/"plan.json")
    report=read(folder/"report.json")
    a=plan["options"]
    require(plan["exe_sha256"]==manifest["exe"] and plan["build"]==manifest and
            (a["route"],a["frame"],a["width"],a["rate"],a["paths"],a["split"],a["warmup"],a["draws"])==
            (name,frame,3840,1,4,54,60,180) and a["variants"]==["ao16","bo16","do16","to16"]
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
    require(sum(b["to16"]["bands"].values())==540 and b["to16"]["feedback"]>0,
            "incomplete dynamic scheduling")
    row=dict(route=name,frame=frame,records=int(stored["scene"][-1]),
             single_fps=b["single"]["median"],p67_fps=b["ao16"]["median"],
             balance_fps=b["bo16"]["median"],bands_fps=b["do16"]["median"],
             combined_fps=b["to16"]["median"],speedup=b["to16"]["vs_single"],
             vs_p67=b["to16"]["vs_control"],p67_p95_ms=b["ao16"]["intervals"]["p95_ms"],
             combined_p95_ms=b["to16"]["intervals"]["p95_ms"],
             combined_p99_ms=b["to16"]["intervals"]["p99_ms"])
    return dict(data=row,sha256=build.digest(folder/"comparison.json"),id=folder.name,scene=stored["scene"],original_geometry_match=stored["scene"][0]==previous["scene"]["geometry"])


def main():
    m=read(build.BUILD/"manifest.json")
    require(m["exe"]==build.digest(build.EXE) and m["pathtrace"]==m["p64_pathtrace"],"build mismatch")
    results=[controls(k,v,m) for k,v in ROUTES.items()]
    rows=[r["data"] for r in results]
    stages=[]
    for name in ("p67-cove-soak-03","p68-cove-soak-"+REV):
        folder=RUNS/name
        f=folder/"stability.json"
        s=read(f)
        t=s["statistics"]
        w=t["first_180_seconds"]
        require(s["passed"] and w["complete"] and t["duration_seconds"]>=180
                and s["sha256"]["game.log"]==build.digest(folder/"game.log"),"incomplete soak")
        if name.startswith("p68-"):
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
              passed_all=all(r["speedup"]>=1.65 for r in rows),soaks=stages,
              cove_logic_change_pct=(stages[-1]["logic_hz"]/stages[0]["logic_hz"]-1)*100)
    for row in rows:
        print(row["route"],"single/p67/fast/bands/both",*[round(row[k+"_fps"],3) for k in ("single","p67","balance","bands","combined")],
              "P95",row["combined_p95_ms"],"P99",row["combined_p99_ms"],"speedup",round(row["speedup"],6))
    write(OUT/"summary.json",json.dumps(data,ensure_ascii=False,allow_nan=False,indent=2)+"\n")
    output=io.StringIO()
    w=csv.DictWriter(output,fieldnames=rows[0].keys(),lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    write(OUT/"performance.csv","\ufeff"+output.getvalue())


if __name__=="__main__":
    main()
