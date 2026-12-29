"""Only summarize verified, matched native P6.1 snapshots and live readbacks."""
import contextlib
import csv
import io
import json
import build
import compare

RUNS=build.ROOT/"runs"
OUT=RUNS/"p61-summary"
REV="02"
require=compare.require

def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def save(path,text):
    if path.exists():
        require(path.read_text(encoding="utf-8")==text,"archive differs")
    else:
        with path.open("x",encoding="utf-8",newline="") as out:
            out.write(text)

def frozen(route,manifest):
    folder=RUNS/f"p61-{route}-fixed-{REV}"
    plan=read(folder/"plan.json")
    a=plan["options"]
    modes=["to16","Sto16","Rto16","Dto16"]
    require(plan["build"]==manifest and a["variants"]==modes and a["route"]==route
            and (a["width"],a["paths"],a["rate"],a["frame"],a["warmup"],a["draws"],a["split"])==
                (3840,4,1,4200,60,180,54) and not a["motion"] and not a["profile_gpu"],"unmatched snapshot")
    warp=read(folder/"report.json")["warp"]
    scene={"cove":"StarCreekGalaxy","lava":"KachikochiLavaGalaxy"}[route]
    require(warp["issued"]==[dict(stage=scene,frame=2620)] and
            len(warp["selected"])==1 and warp["selected"][0]["scenario"]==1,"wrong route")
    with contextlib.redirect_stdout(io.StringIO()):
        compare.replay(folder.name)
    results=read(folder/"comparison.json")["blocks"]
    rows=[]
    for mode in modes:
        block=results[mode]
        p,w=block["gpu"]
        info=block["prune"]
        require(info["traces"]==info["draws"]==600 and not block["wire"]["enabled"],"missing pair")
        rows.append(dict(route=route,mode=mode,primary_find_us=p["find_us"],worker_find_us=w["find_us"],
            worker_commands_us=w["commands_us"],primary_commands_us=p["commands_us"],
            scene_reuse=info["reused"],fallback=info["fallback"],raster_eligible=info["eligible"],
            extra_draws_omitted=info["extra"],clipped=info["clipped"],
            scissor_reduction_pct=100*info["area_saved"]/info["area_before"] if info["area_before"] else None,
            fps=block["median"],fps_change_pct=(block["median"]/results["to16"]["median"]-1)*100,
            single_fps=results["single"]["median"],vs_single=block["vs_single"],
            gpu_interval_p95_ms=block["intervals"]["p95_ms"],gpu_interval_p99_ms=block["intervals"]["p99_ms"]))
    return rows

def audit(name,manifest):
    folder=RUNS/f"p61-{name}-{REV}"
    result=read(folder/"p61-check.json")
    verify=result["image_check"]
    require(result["passed"] and read(folder/"plan.json")["build"]==manifest and
            verify["pairs"]>0 and verify["seam"]==verify["changed"]==0 and
            result["log_sha256"]==build.digest(folder/"game.log"),"incomplete lossless check")
    return dict(id=folder.name,pairs=verify["pairs"],traces=result["wire"]["traces"],
                prune=result["prune"],sha256=build.digest(folder/"p61-check.json"))

def water(manifest):
    results=[]
    for name in ("p68-cove-soak-02",f"p61-cove-soak-{REV}"):
        folder=RUNS/name
        s=read(folder/"stability.json")
        t=s["statistics"]
        w=t["first_180_seconds"]
        require(s["passed"] and w["complete"] and t["duration_seconds"]>=180
                and s["sha256"]["game.log"]==build.digest(folder/"game.log"),"incomplete soak")
        if name.startswith("p61-"):
            require(s["executable"]==manifest["exe"] and not s["compress"] and s["prune"]["scene"]
                    and s["prune"]["reused_traces"]>0 and s["lighting"]["opaque"]["enabled"]
                    and s["pairing"]["enabled"],"wrong soak options")
        results.append(dict(id=name,logic_hz=w["logic"]["hz"],present_hz=w["present"]["hz"],
            traced_hz=w["traced_present"]["hz"],p95_ms=w["present"]["interval_us"]["p95"]/1000,
            p99_ms=w["present"]["interval_us"]["p99"]/1000,max_ms=w["present"]["interval_us"]["max"]/1000,
            counts=w["counts"],prune=s.get("prune"),sha256=build.digest(folder/"stability.json")))
    return results

def main():
    m=read(build.BUILD/"manifest.json")
    require(m["exe"]==build.digest(build.EXE) and m["parent"]==build.PARENT_SHA,"unexpected binary")
    rows=frozen("lava",m)+frozen("cove",m)
    images=[audit(k,m) for k in ("flip","lava-raw","cove-raw")]
    soaks=water(m)
    require(all(v["prune"]["checked"]==v["prune"]["audit"]==v["pairs"]//7 for v in images),
            "independent CPU scene audit coverage incomplete")
    OUT.mkdir(exist_ok=True)
    stream=io.StringIO()
    writer=csv.DictWriter(stream,fieldnames=rows[0].keys(),lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    save(OUT/"performance.csv","\ufeff"+stream.getvalue())
    summary=dict(exe=m["exe"],images=images,rows=rows,soaks=soaks,pairs=sum(x["pairs"] for x in images),target=1.65)
    save(OUT/"summary.json",json.dumps(summary,indent=2,allow_nan=False)+"\n")
    print("Pairs",summary["pairs"])
    for row in rows:
        print(row["route"],row["mode"],*(round(row[k],3) if row[k]!=None else "-" for k in list(row)[2:]))

if __name__=="__main__":
    main()
