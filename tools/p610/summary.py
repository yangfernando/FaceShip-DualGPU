"""Aggregate the two native targeted P6.10 comparisons and decoded readbacks."""
import contextlib
import csv
import io
import json
from pathlib import Path
import build
import compare

RUNS=build.ROOT/"runs"
OUT=RUNS/"p610-summary"
REV="02"
require=compare.require

def read(p):
    return json.loads(p.read_text(encoding="utf-8-sig"))

def save(p,text):
    if p.exists():
        require(p.read_text(encoding="utf-8")==text,"archive differs")
    else:
        with p.open("x",encoding="utf-8",newline="") as f:
            f.write(text)

def frozen(route,reference,manifest):
    folder=RUNS/f"p610-{route}-fixed-{REV}"
    plan=read(folder/"plan.json")
    a=plan["options"]
    modes=["to16","hto16","zto16",reference,"h"+reference,"z"+reference]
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
        baseline=results[mode.lstrip("hz")]
        block=results[mode]
        wire=block["wire"]
        require(wire["traces"]==600 and wire["packets"]==2400 and
                0<wire["measured_sent"] and wire["measured_raw"]>0,"empty transport")
        if "@" in mode:
            share=int(mode.split("@")[-1])
            require(block["rows"]=={str(share):540} and wire["measured_raw"]==
                    540*3840*(2160-2160*share//100)*24,"different fixed region")
        rows.append(dict(route=route,mode=mode,split="fixed" if "@" in mode else "adaptive",
            codec="hybrid" if mode.startswith("h") else "sparse" if mode.startswith("z") else "raw",
            raw_MB=wire["measured_raw"]/540e6,sent_MB=wire["avg_bytes"]/1e6,
            saved_pct=wire["saved_pct"],primary_copy_ms=block["gpu"][0]["total_copy_us"]/1000,
            primary_tail_p95_ms=wire["tail_p95_ms"],gpu_interval_p95_ms=block["intervals"]["p95_ms"],
            fps=block["median"],fps_change_pct=(block["median"]/baseline["median"]-1)*100,
            single_fps=results["single"]["median"],vs_single=block["vs_single"]))
    return rows

def audit(name,expected,manifest):
    folder=RUNS/f"p610-{name}-{REV}"
    result=read(folder/"p610-check.json")
    verify=result["image_check"]
    wire=result["wire"]
    require(result["passed"] and read(folder/"plan.json")["build"]==manifest and
            result["compress"] and result["hybrid"]==expected and
            verify["pairs"]==7*len(wire["samples"])>0 and verify["seam"]==verify["changed"]==0 and
            result["log_sha256"]==build.digest(folder/"game.log"),"incomplete lossless check")
    return dict(id=folder.name,pairs=verify["pairs"],traces=wire["traces"],samples=wire["samples"],
                sha256=build.digest(folder/"p610-check.json"))

def main():
    m=read(build.BUILD/"manifest.json")
    require(m["exe"]==build.digest(build.EXE) and m["parent"]==build.PARENT_SHA,"unexpected binary")
    rows=frozen("lava","o32@42",m)+frozen("cove","o64@58",m)
    images=[audit(k,b,m) for k,b in [("flip",True),("lava-raw",False),("cove-raw",True)]]
    OUT.mkdir(exist_ok=True)
    stream=io.StringIO()
    writer=csv.DictWriter(stream,fieldnames=rows[0].keys(),lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    save(OUT/"performance.csv","\ufeff"+stream.getvalue())
    summary=dict(exe=m["exe"],codec=m["p610"],images=images,rows=rows,
                 pairs=sum(x["pairs"] for x in images),target=1.65)
    save(OUT/"summary.json",json.dumps(summary,indent=2,allow_nan=False)+"\n")
    print("Pairs",summary["pairs"])
    for row in rows:
        print(row["route"],row["mode"],*(round(row[k],3) for k in list(row)[4:]))

if __name__=="__main__":
    main()
