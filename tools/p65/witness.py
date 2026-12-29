"""Bind a human-reviewed scene witness to the exact runs and selected input.
No inference from warp commands alone. Supply a description after inspecting the PNG.
"""
from pathlib import Path
import argparse
import hashlib
import csv
import json
import re
import struct

ROOT=Path(__file__).resolve().parents[2]
RUNS=ROOT/'runs'
ANCHORS={'cove':4200,'lava':4200,'hub':3600,'sky':4000}
STAGES={'cove':'StarCreekGalaxy','lava':'KachikochiLavaGalaxy','hub':'MarioFaceShipGalaxy','sky':'IslandFleetGalaxy'}

def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()

def load(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))

def verify(ok,reason):
    if not ok: raise ValueError(reason)

def run(name):
    verify(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid ID")
    p=(RUNS/name).resolve()
    verify(p.parent==RUNS,"outside runs")
    return p

def mark(p,data):
    f=p/"scene.json"
    if f.exists():
        verify(data==load(f),"existing evidence conflicts")
        return
    text=json.dumps(data,ensure_ascii=False,indent=2)
    with f.open("x",encoding="utf-8") as file:
        file.write(text)

def base(p,route,frame,text):
    plan,report=(load(p/f) for f in ('plan.json','report.json'))
    exe=plan["exe_sha256"]
    verify(plan["options"]["route"]==route and plan["build"]["exe"]==exe==load(ROOT/'build/p64/manifest.json')["exe"]
           and report["passed"] and report["dual"],"unsuccessful or different run")
    target=STAGES[route]
    warp=report["warp"]
    verify(warp["issued"]==[dict(stage=target,frame=2620)] and
           len(warp["selected"])==1 and warp["selected"][0]["scenario"]==1,"wrong stage")
    return dict(confirmed=True,route=route,stage=target,frame=frame,evidence=text,
                exe_sha256=exe,log_sha256=digest(p/"game.log"))

def capture(p,name):
    with (p/'game.log').open(encoding="utf-8",errors="replace") as f:
        pattern=re.compile(r"^ctl: shot "+re.escape(name)+r" written, frame (\d+)$")
        ids=[int(m[1]) for line in f if (m:=pattern.match(line.strip()))]
    verify(len(ids)==1 and (p/name).stat().st_size>100,"missing game capture "+name)
    return ids[0]

def pair(route,text):
    anchor=ANCHORS[route]
    raw=run("p64-sky-01" if route=="sky" else f"p65-{route}-raw-01")
    bench=run("p64-fixed-01" if route=="sky" else f"p65-{route}-fixed-01")
    if route=="sky":
        png=run("p0-sky-img-01")/"images/frame-003960.png"
        witness_frame=3960
    else:
        png=raw/"scene.png"
        witness_frame=capture(raw,"scene.png")
    verify(abs(witness_frame-anchor)<=100,"witness too far from selected frame")
    matches=list((raw/"p2").glob(f"primary-g{anchor}-t*.json"))
    verify(len(matches)==1,"missing selected frame")
    meta=load(matches[0])
    verify(meta["full_split_equal"] and meta["direct_equal"] and meta["game_frame"]==anchor,"invalid sample")
    corners=struct.unpack("<32I",matches[0].with_suffix(".constants.bin").read_bytes())[16]
    with (raw/"frames.csv").open(newline="",encoding="utf-8-sig") as file:
        draws=next(int(r["draws"]) for r in csv.DictReader(file) if int(r["game_frame"])==anchor)
    with (bench/"game.log").open(encoding="utf-8",errors="replace") as file:
        event=next(line for line in file if line.startswith("[p4-trace] "))
    d=dict(field.split("=",1) for field in event.strip().split()[1:])
    verify(int(d["game_frame"])==anchor and d["width"]=="3840" and d["rows"]=="2160","wrong frozen draw")
    with (bench/"frames.csv").open(newline="",encoding="utf-8-sig") as file:
        frozen_draws=next(int(r["draws"]) for r in csv.DictReader(file) if int(r["game_frame"])==anchor)
    counts=(draws,meta["records"],corners)
    frozen=(frozen_draws,int(d["records"]),int(d["corners"]))
    print(route,witness_frame,counts,frozen)
    verify(all(abs(x-y)<=max(2,.02*x) for x,y in zip(counts,frozen)),"investigate mismatched scene counts")
    for folder in (raw,bench):
        data=base(folder,route,anchor,text)
        data.update(image_sha256=digest(png),image=str(png.relative_to(ROOT)),witness_frame=witness_frame,
                    method="visual check and same-route cross-run geometry counts; not frame-identical proof",
                    raw_counts=counts,frozen_counts=frozen,signature=d["signature"],geometry=d["geometry"])
        data["raw_counts"]=list(counts)
        data["frozen_counts"]=list(frozen)
        mark(folder,data)

def soak(name,text,end):
    p=run(name)
    route=load(p/"plan.json")["options"]["route"]
    first,last=capture(p,"scene.png"),capture(p,"end.png")
    verify(2800<first<4500<last and bool(end),"missing in-level evidence")
    data=base(p,route,first,text)
    data.update(image_sha256=digest(p/"scene.png"),end_frame=last,end_confirmed=True,
                end_evidence=end,end_image_sha256=digest(p/"end.png"))
    print(route,first,last)
    mark(p,data)

if __name__=="__main__":
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument("route_or_soak_id")
    ap.add_argument("--seen",required=True)
    ap.add_argument("--end")
    a=ap.parse_args()
    if a.route_or_soak_id in ANCHORS:
        pair(a.route_or_soak_id,a.seen)
    else:
        soak(a.route_or_soak_id,a.seen,a.end)
