"""Isolated Windows P4 Next launch, adaptive scheduling, worker selection and 1..8 path budgets."""
import argparse
import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from build import BUILD, EXE, ROOT, P2, digest


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


recipe = module("p2recipe", P2 / "accept.py")
baseline = recipe.baseline
transport = module("transport", ROOT / "tools/validation/transport.py")
probe = ROOT / "build/p1-async/release/vk-transfer.exe"
ROUTES = recipe.ROUTES


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("id", nargs="?", help="unique run ID, defaults to timestamp")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--single", action="store_true", help="one GPU (default)")
    group.add_argument("--mgpu", action="store_true", help="prefer dual, allow startup fallback")
    group.add_argument("--require-dual", action="store_true", help="reject startup fallback")
    p.add_argument("--route", choices=["play", *ROUTES], default="play")
    p.add_argument("--width", type=int, choices=[1280,1920,3840], default=1920)
    p.add_argument("--rate", type=int, choices=[1,2], default=1)
    p.add_argument("--paths", type=int, choices=range(1,9), default=1)
    p.add_argument("--bounces", type=int, choices=range(1,9), default=4,
                   help="maximum diffuse path length for this process only")
    p.add_argument("--adaptive", action="store_true", help="enable feedback-based dual row assignment")
    p.add_argument("--local-worker", action="store_true", help="limit the worker's first-hit work to its rows")
    p.add_argument("--seconds", type=int, default=90)
    p.add_argument("--split", type=int, help="percent of upper rows, 0 == one full dispatch (single only)")
    p.add_argument("--interpolate", action="store_true", help="enable interpolation on scripted runs")
    p.add_argument("--transfer", choices=("serial","primary","both"), default="both",
                   help="transfer mode when running two devices")
    p.add_argument("--reverse", action="store_true", help="swap primary and worker PCI addresses")
    p.add_argument("--flip", action="store_true", help="give worker upper rows")
    check = p.add_mutually_exclusive_group()
    check.add_argument("--frames", type=int, nargs="+", help="read back merged and reference raw textures")
    check.add_argument("--images", action="store_true", help="seven 4K screenshots for the Sky Station route")
    check.add_argument("--fail-probe", action="store_true", help="simulate an unavailable worker")
    check.add_argument("--stale", type=int, help="deliberately mismatch one trace serial")
    a = p.parse_args(argv)
    if not a.id:
        a.id = datetime.datetime.now().strftime("p4next-%Y%m%d-%H%M%S-%f")
    a.dual = a.mgpu or a.require_dual
    if a.split is None:
        a.split = 50 if a.dual else 0
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}", a.id):
        p.error("invalid run ID")
    if not (0 <= a.split <= 99) or a.dual and not a.split or a.seconds < 1:
        p.error("dual needs --split 1..99, seconds must be positive")
    if not a.dual and (a.reverse or a.flip or a.fail_probe or a.stale is not None or a.adaptive or a.local_worker):
        p.error("dual-only option")
    if a.stale is not None and (a.stale < 1 or not a.require_dual):
        p.error("--stale needs a positive trace number and --require-dual")
    if a.frames and (min(a.frames) < 1 or a.split == 0):
        p.error("invalid frame or missing split")
    if a.route == "play" and (a.frames or a.images or a.stale is not None):
        p.error("readback and runtime injection only supported on scripted runs")
    if a.images and (a.route != "sky" or a.width != 3840):
        p.error("--images requires --route sky --width 3840")
    return a


def preflight(a, out):
    if a.fail_probe:
        raise ValueError("injected worker probe failure")
    directed = ("01:00.0", "03:00.0") if a.reverse else ("03:00.0","01:00.0")
    case = dict(src=directed[0], dst=directed[1], width=a.width, height=a.width*9//16,
                rate=a.rate, frames=5, warmup=1, mode="import", segments=4, delay_ms=0, verify=True)
    transport.invoke(out,"devices",probe,["--list"],30)
    inv = transport.inventory(transport.read_result(out,"devices",["--list"]),True)
    args = transport.cli(case)
    transport.invoke(out,"probe",probe,args,30)
    raw = transport.read_result(out,"probe",args)
    return dict(binary=digest(probe),devices=inv,verify=transport.validate(raw,case,inv))


def check_budget(log, a, dual):
    lines = [line for line in log.splitlines() if line.startswith("[p45-budget]")]
    cards = ["01:00.0", "03:00.0"]
    if dual and a.reverse:
        cards.reverse()
    roles = set()
    for line in lines:
        fields = dict(item.split("=",1) for item in line.split()[1:])
        worker = int(fields["worker"])
        if (worker not in (0,1) or worker > int(dual)
                or (dual and fields["pci"] != cards[worker])
                or [int(fields[key]) for key in ("paths","bounces","rate")] != [a.paths,a.bounces,a.rate]
                or int(fields["trace_frame"]) < 1):
            raise ValueError(f"unexpected tracing budget: {line}")
        roles.add(worker)
    if roles != ({0,1} if dual else {0}):
        raise ValueError("missing device budget evidence")
    return dict(paths=a.paths, bounces=a.bounces, rate=a.rate, workers=sorted(roles))


def launch(a):
    manifest = json.loads((BUILD/"manifest.json").read_text())
    if digest(EXE) != manifest["exe"]:
        raise ValueError("P4 Next executable mismatch")
    disc = ROOT/"inputs/DATA"
    info = baseline.check_disc(disc)
    if info["dol_sha256"] != "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281":
        raise ValueError("game input mismatch")
    out = ROOT/"runs"/a.id
    out.mkdir(exist_ok=False)
    play = a.route == "play"
    nand = ROOT/"runs/p4next-play-data/nand" if play else out/"nand"
    nand.mkdir(parents=True, exist_ok=play)
    config = baseline.settings(4, a.width)
    if not (a.interpolate or play):
        config = config.replace("frame_interpolation = true","frame_interpolation = false")
    (out/"settings.toml").write_text(config, encoding="utf-8")
    argv = [a.id,"--disc",str(disc),"--game",str(EXE),"--width",str(a.width),
            "--seconds",str(a.seconds),"--rate",str(a.rate)]
    if play:
        width = min(a.width,1920)
        cmd = [str(EXE),"--disc",str(disc),"--nand",str(nand),"--settings",str(out/"settings.toml"),
               "--window",f"{width}x{width*9//16}","--aspect","16:9","--no-mods","--overlay","off"]
        flags = {"SB4_PT_DENOISE":"1","SB4_PT_PATHS":str(a.paths),"SB4_PT_RATE":str(a.rate)}
    else:
        argv.extend(["--mode", "capture" if a.images else "timing"])
        if a.route != "title":
            argv += ["--new-file","--stage-anywhere",*ROUTES[a.route]]
        if a.images:
            argv += ["--dump-from","3240","--dump-every","180","--dump-to","4320"]
            (out/"images").mkdir()
        script = baseline.parse_args(argv)
        # The unchanged P0 parser accepts only 1..4. Forward the already validated
        # P4 Next value to the same route builder without persisting an invalid menu setting.
        script.paths = a.paths
        cmd, flags = baseline.launch_args(script,out)
    flags["SB4_P4_BOUNCES"] = str(a.bounces)
    result = dict(mode="play" if play else "capture" if a.images else "timing", passed=False,
                  dual=a.dual, fallback=None)
    try:
        if a.dual:
            try:
                result["probe"] = preflight(a,out)
            except (OSError,ValueError,TypeError,KeyError) as e:
                result["fallback"] = str(e)
                if a.require_dual:
                    raise ValueError(f"strict preflight failed: {e}") from e
                result["dual"] = False
                print("Worker preflight failed, starting single:",e,flush=True)
        if result["dual"]:
            flags.update(SB4_P2_MIRROR="1",SB4_P3="1",SB4_P41_MODE=a.transfer)
            if a.adaptive:
                flags["SB4_ADAPTIVE"]="1"
            if a.local_worker:
                flags["SB4_LOCAL_WORKER"]="1"
            if a.reverse:
                flags["SB4_P3_REVERSE"]="1"
            if a.flip:
                flags["SB4_P3_FLIP"]="1"
            if a.stale:
                flags["SB4_P3_INJECT_STALE"]=str(a.stale)
        flags["SB4_P2_SPLIT"]=str(a.split)
        if a.frames:
            flags["SB4_P2_FRAMES"]=",".join(map(str,sorted(set(a.frames))))
            if shutil.disk_usage(out).free < 4_000_000_000 + a.width**2*64*len(a.frames):
                raise OSError("insufficient free disk for readbacks")
        def execute():
            env = {k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
            env.update(flags)
            baseline.save(out/"plan.json",dict(options=vars(a),command=cmd,env=flags,input=info,settings=config,
                          build=manifest,exe_sha256=manifest["exe"],dual=result["dual"],fallback=result["fallback"]))
            with (out/"game.log").open("xb") as stream:
                proc=subprocess.run(cmd,cwd=out,env=env,stdout=stream,stderr=subprocess.STDOUT,
                                    timeout=None if play else a.seconds+65, check=False)
            result["exit_code"]=proc.returncode
            return (out/"game.log").read_text(encoding="utf-8",errors="replace")
        log=execute()
        if (a.mgpu and result["dual"] and "[p3-ready]" not in log and "first picture handed" not in log
                and result["exit_code"] not in (0,2)):
            result["fallback"]=f"dual initialization failed, exit {result['exit_code']}"
            result["dual"]=False
            for name in ("game.log","plan.json"):
                (out/name).rename(out/("init-"+name))
            for k in list(flags):
                if k.startswith(("SB4_P3","SB4_P41")) or k in ("SB4_P2_MIRROR","SB4_ADAPTIVE","SB4_LOCAL_WORKER"):
                    del flags[k]
            print("Dual initialization failed, starting single",flush=True)
            log=execute()
        if digest(EXE)!=manifest["exe"]:
            raise ValueError("program changed during run")
        if a.stale or any(tag in log for tag in ("[p41-error]", "[p3-error]", "[crash]", "[p2-error]",
                "[p4-error]", "[p45-error]", "[adaptive-error]", "[local-error]", "path tracing is off")):
            raise ValueError("injection test or render failure, see game.log")
        if result["dual"] and ("[p3-ready]" not in log or "[p3-bridge]" not in log or "[p41-dma]" not in log):
            raise ValueError("missing live dual bridge evidence")
        result["budget"] = check_budget(log,a,result["dual"])
        if play:
            if result["exit_code"]!=0:
                raise ValueError("unexpected game exit")
        else:
            baseline.verify_stop(result["exit_code"],log)
            result.update(baseline.trace_report(log))
            baseline.verify_renderer(result,a.width)
            result["warp"]=baseline.warp_report(log,script.stage)
            if script.stage and (not any(w["stage"]==script.stage.split(":")[0] for w in result["warp"]["issued"])
                                 or not any(w["scenario"]==1 for w in result["warp"]["selected"])):
                raise ValueError("target stage not selected")
            if a.images:
                result["image_sha256"]={p.name:digest(p) for p in (out/"images").glob("*.png")}
                if set(result["image_sha256"])!={f"frame-{f:06d}.png" for f in range(3240,4321,180)}:
                    raise ValueError("missing images")
            else:
                result["window"]=baseline.summarize_rows(out/"frames.csv",0)
        result["passed"]=True
    except Exception as e:
        result["error"]=str(e)
        raise
    finally:
        baseline.save(out/"report.json",result)
    print(out/"report.json")


if __name__=="__main__":
    try:
        launch(parse(sys.argv[1:]))
    except (OSError,ValueError,subprocess.TimeoutExpired) as e:
        sys.exit(f"FAIL: {e}")
