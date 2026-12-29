"""Recheck P6.1 scene classification and worker raster pruning offline.

python -B tools/p61/check.py [--check | --diagnostic] ID ...
verify_prune(scope, scene, raster) also accepts one frozen stage including warmup.
"""
import argparse
from collections import Counter
import importlib.util
import io
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent


def load(name,path):
    spec = importlib.util.spec_from_file_location("_p61_offline_"+name,path)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def dependencies():
    paths = sys.path.copy()
    try:
        b = load("build",HERE/"build.py")
        base = load("p610",b.P610/"check.py")
        base.require(b.ROOT==base.ROOT and b.COMMIT==base.build.COMMIT,"wrong P6.10 base")
        return b,base
    finally:
        sys.path[:] = paths


build,p610 = dependencies()
p68,p67,p64,p63 = p610.p68,p610.p67,p610.p64,p610.p63
geometry,Bands,direct_time = p610.geometry,p610.Bands,p610.direct_time
verify_wire,subcheck,opaque_check = p610.verify_wire,p610.subcheck,p610.opaque_check
read,digest,require,match = p610.read,p610.digest,p610.require,p610.match
ROOT = build.ROOT


def source_evidence(manifest):
    """Rebuild only the three permitted source edits in memory."""
    parent = read(build.PREVIOUS/"manifest.json")
    require(manifest["parent"]==build.PARENT_SHA==parent["exe"] and manifest["stable_emitters"] is True
            and manifest["commit"]==build.COMMIT and manifest==read(build.BUILD/"manifest.json")
            and manifest["exe"]==digest(build.EXE),"different binary, upstream or P6.10 parent")
    previous = p610.source_evidence(parent)
    renderer = "crates/render/src/renderer.rs"
    files = manifest["sources"]
    require(files.keys()==parent["sources"].keys(),"unexpected generated files")
    for key,value in files.items():
        file = (build.TREE/key).resolve()
        require(file.is_relative_to(build.TREE.resolve()) and digest(file)==value,
                f"changed generated file {key}")
        if key!=renderer:
            require(value==parent["sources"][key],f"unexpected change outside renderer: {key}")
    for key in ("pathtrace","opaque_bounce","direct_compact","p610"):
        require(digest(build.TREE/f"crates/render/shaders/{key}.spv")==manifest[key]==parent[key],
                f"changed shader {key}")
    source = (build.PREVIOUS/"src"/renderer).read_text(encoding="utf-8")
    for name in ("mode","scene","raster","resize"):
        file = HERE/(name+".py")
        require(digest(file)==manifest["tools"]["tools/p61/"+file.name], f"changed {name} generator")
        if name!="mode":
            template = file.with_suffix(".rs")
            require(digest(template)==manifest["tools"]["tools/p61/"+template.name],
                    f"changed {name} template")
        source = load(name,file).transform(source)
    require(source==(build.TREE/renderer).read_text(encoding="utf-8"),"unexpected renderer changes")
    return dict(parent_sha256=manifest["parent"],renderer_sha256=files[renderer],p610=previous,
                trace_sha256=previous["trace_sha256"],bridge_sha256=previous["bridge_sha256"],
                codec_spv=previous["codec_spv"],opaque=previous["opaque"])


def settings(plan,report):
    opts = p610.settings(plan,report)
    for name in ("scene","raster"):
        flag = opts[name]
        require(type(flag) is bool and plan["env"]["SB4_P61_"+name.upper()]==str(int(flag))
                and report["prune"][name] is flag, f"{name} pruning mismatch")
    return opts


def scene_counts(r, draw, game, traced, audit):
    names = ("worker","primary","builds","reused","fallback","candidates","lights","placements","far",
             "audit","checked")
    require(r.keys()==set(names)|{"commands","draw","game_frame","traced"} and
            all(type(v) is int and v>=0 for v in r.values()), f"invalid scene fields at {draw}")
    match(r,draw=draw,game_frame=game,traced=int(traced),audit=int(audit))
    w,p,reuse = r["worker"],r["primary"],r["reused"]
    require(w<=1 and p<=1 and reuse<=min(w,p) and (not traced or w==p==1),
            f"scene source missing at {draw}")
    match(r,builds=w+p-reuse+audit*reuse,fallback=p-reuse,checked=audit*reuse)
    require(r["candidates"]<=w*r["commands"] and (not traced or r["commands"]>0),
            f"incorrect candidate count at {draw}")
    require(max(r[k] for k in ("lights","placements","far"))<=reuse*r["candidates"],
            f"scene analysis outside reused candidates at {draw}")
    return {k:r[k] for k in names}


RASTER = ("eligible","total","kept","omitted","baseline","extra","clipped","no_write","cleared",
          "copies","depth_copies","clears","presents","area_before","area_after")


def raster_counts(r, draw, game, legacy, bridge):
    require(r.keys()==set(RASTER)|{"worker","game_frame","draw","slot"} and
            all(type(v) is int and v>=0 for v in r.values()), f"invalid raster fields at {draw}")
    match(r,worker=1,draw=draw,game_frame=game)
    require(r["slot"]<3 and r["eligible"]<=1 and r["total"]==r["kept"]+r["omitted"] and
            r["omitted"]==r["baseline"]+r["extra"]==r["no_write"]+r["cleared"] and
            r["no_write"]<=r["extra"] and r["clipped"]<=r["kept"] and
            r["area_before"]-r["area_after"]>=r["clipped"] and
            r["depth_copies"]<=r["copies"],f"raster counters disagree at {draw}")
    if not r["eligible"]:
        match(r,extra=0,clipped=0,area_before=0,area_after=0)
    elif r["clears"]==0:
        # With no clear, later commands cannot prove any written pixels
        # dead. The 02 fast path does no spatial analysis: both area fields
        # are absent measurements (logged as zero), not eliminated pixels.
        match(r,baseline=0,cleared=0,clipped=0,area_before=0,area_after=0,
              extra=r["omitted"],no_write=r["omitted"])
    else:
        require(r["area_after"]>=r["kept"] and bool(r["kept"])==bool(r["area_after"]),
                f"empty or impossible retained scissor at {draw}")
    match(legacy,game_frame=game,omitted=r["omitted"],copies=r["copies"])
    if bridge:
        match(r,slot=bridge["worker_f"])
    return {k:r[k] for k in RASTER}


def verify_prune(scope, scene, raster, *, frames=None):
    """Pair events by renderer draw, including repeated game frames and unshown work.

    The scene counter counts CPU classifications. Area sums only the scaled
    scissors on spatially analysed draws, not actual executed fragments.
    """
    require(type(scene) is bool and type(raster) is bool, "boolean prune modes required")
    selected = set(frames or ())
    totals = Counter({k:0 for k in ("draws","traces","worker","primary","builds","reused",
        "fallback","candidates","lights","placements","far","audit","checked","reused_traces",*RASTER)})
    current = None
    last_draw = last_trace = last_game = complete = None
    blocks = 0
    fixed_dual = None
    tags = ("[p67-motion-copy]","[p61-scene]","[p61-raster]","[p61-error]","[p4-raster]",
            "[p3-bridge]","[p3-dispatch]","[p4-trace]",
            "[p4-block]","[p2-mirror] complete")

    def finish(frame):
        nonlocal last_trace
        if frame is None:
            return
        draw,game = frame["draw"],frame["game_frame"]
        b = frame.get("p3-bridge")
        require(("p61-scene" in frame)==scene and ("p61-raster" in frame)==raster,
                f"missing or unsolicited prune evidence at draw {draw}")
        if b:
            n = b["trace_frame"]
            require(n>0 and (last_trace is None or n==last_trace+1),f"trace discontinuity {n}")
            for role,key in ((0,"primary_f"),(1,"worker_f")):
                marker = frame.get(f"dispatch{role}")
                require(marker and marker["audit"] in (0,1), f"missing device dispatch at {draw}")
                match(marker,trace_frame=n,slot=b[key],full=marker["audit"]*(1-role))
            audit = frame["dispatch0"]["audit"]
            require(audit==frame["dispatch1"]["audit"] and
                    (frames is None or audit==int(game in selected)),f"audit tag mismatch at {draw}")
            last_trace = n
            totals["traces"] += 1
        else:
            require("dispatch0" not in frame and "dispatch1" not in frame, "unpaired dispatch")
            audit = int(game in selected)
        if scene:
            counts = scene_counts(frame["p61-scene"],draw,game,b is not None,audit)
            totals.update(counts)
            totals["reused_traces"] += int(bool(b))*counts["reused"]
        if raster:
            require("p4-raster" in frame, f"missing original raster evidence at {draw}")
            counts = raster_counts(frame["p61-raster"],draw,game,frame["p4-raster"],b)
            totals.update(counts)
            if scene:
                require(sum(counts[k] for k in ("total","copies","clears","presents"))+frame["p4-raster"]["reads_skipped"]
                        <=frame["p61-scene"]["commands"],f"more commands than inputs at {draw}")
        if "trace0" in frame or "trace1" in frame:
            require(b and "trace0" in frame and "trace1" in frame, "unpaired frozen scene")
            for role,key in ((0,"primary_f"),(1,"worker_f")):
                trace = frame[f"trace{role}"]
                match(trace,trace_frame=b["trace_frame"],slot=b[key],resources=b["resources"])
                if raster:
                    match(trace,draws=frame["p61-raster"]["total"])
        totals["draws"] += 1

    for line in io.StringIO(scope) if isinstance(scope,str) else scope:
        if not line.startswith(tags):
            continue
        if line.startswith("[p2-mirror] complete"):
            require(complete is None,"duplicate mirror completion")
            complete = subcheck.fields(line.replace(" complete "," ",1))
            continue
        tag = line.partition(" ")[0][1:-1]
        r = subcheck.fields(line)
        if tag=="p4-block":
            require(r["devices"] in (1,2) and (fixed_dual is None or fixed_dual==(r["devices"]==2)),
                    "device count changed inside stage")
            fixed_dual = r["devices"]==2
            blocks += r["draws"]
            continue
        if tag=="p67-motion-copy":
            finish(current)
            draw,game = r["draw"],r["game_frame"]
            require(draw>0 and game>0 and (last_draw is None or draw==last_draw+1 and game>=last_game),
                    f"paired draw discontinuity at {draw}")
            last_draw,last_game = draw,game
            current = dict(draw=draw,game_frame=game)
            continue
        if tag=="p4-trace" and current is None and r["worker"]==0 and not (scene or raster):
            # Single-card frozen reference, outside the paired draw stream.
            continue
        require(current is not None and tag in ("p3-dispatch","p4-trace","p61-scene","p61-raster","p4-raster","p3-bridge"),
                f"unexpected [{tag}] outside paired work")
        key = tag
        if tag in ("p3-dispatch","p4-trace"):
            require(r["worker"] in (0,1),"invalid renderer role")
            key = tag.split("-")[1]+str(r["worker"])
        require(key not in current and "p61-scene" not in current, f"duplicate or late {tag}")
        match(r,game_frame=current["game_frame"])
        if tag=="p61-raster":
            require("p4-raster" not in current and "p3-bridge" not in current,"late raster analysis")
        current[key]=r
    finish(current)
    if complete is not None:
        match(complete,draws=totals["draws"],traces=totals["traces"])
        require(last_draw==totals["draws"] and last_trace==totals["traces"],"incomplete live draw history")
    if fixed_dual is not None:
        require(totals["traces"]==totals["draws"]==blocks*int(fixed_dual),
                "benchmark draw count differs, including warmup")
    require(not (scene or raster) or totals["draws"]>0,"enabled pruning has no paired draws")
    return dict(totals,scene=scene,raster=raster,
                reuse_fraction=totals["reused"]/totals["primary"] if totals["primary"] else None,
                area_saved=totals["area_before"]-totals["area_after"])


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    plan,report = [read(folder/file) for file in ("plan.json","report.json")]
    opts = settings(plan,report)
    evidence = source_evidence(plan["build"])
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as log:
        prune = verify_prune(log,opts["scene"],opts["raster"],frames=opts["frames"] or ())
    # Keep the entire lossless transport/image/soak replay in a private module.
    def verified(manifest):
        require(manifest==plan["build"],"run changed during source validation")
        return evidence
    old = p610.build,p610.source_evidence
    try:
        p610.build,p610.source_evidence = build,verified
        result = p610.evaluate(name)
    finally:
        p610.build,p610.source_evidence = old
    require(prune["traces"]==result["wire"]["traces"] and
            prune["draws"]==report["window"]["frame_log_rows"],"incomplete prune coverage")
    return dict(result,prune=prune,schema=result["schema"].replace("faceship.p610.","faceship.p61."))


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--check",action="store_true",help="verify without writing")
    parser.add_argument("--diagnostic",action="store_true",help="inspect only, no acceptance")
    args = parser.parse_args(argv)
    passed = True
    for name in args.ids:
        result = evaluate(name)
        passed &= result["passed"]
        r = result["prune"]
        print(name,"diagnostic" if args.diagnostic else "PASS" if result["passed"] else "FAIL",
              "draws",r["draws"],"traces",r["traces"],"scene reuse",r["reused"],"fallback",r["fallback"],
              "additional omissions",r["extra"],"clipped",r["clipped"])
        if "image_check" in result:
            print("  pairs",result["image_check"]["pairs"],"seam",result["image_check"]["seam"])
        if result.get("reasons"):
            print(result["reasons"])
        out = ROOT/"runs"/name/("stability.json" if "statistics" in result else "p61-check.json")
        if not args.diagnostic:
            if out.exists():
                require(read(out)==json.loads(json.dumps(result,allow_nan=False)),"saved result differs")
            elif not args.check and result["passed"]:
                p68.stability.save(out,result)
    return 0 if passed or args.diagnostic else 1


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
