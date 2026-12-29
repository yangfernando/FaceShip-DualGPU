"""Launch one isolated P4 fixed-scene replay. No in-game timeout or automatic fallback."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def dependencies():
    # P2/P3 use top-level imports. Temporarily isolate them from P0 and P4.
    old_path = sys.path.copy()
    previous = {key: sys.modules.get(key) for key in ("run", "build", "dispatch_check")}
    try:
        build = load("_p4_build", HERE/"build.py")
        sys.modules["build"] = load("_p4_dep_build3", build.P3/"build.py")
        sys.modules["dispatch_check"] = load("_p4_dep_dispatch",build.P3/"dispatch_check.py")
        sys.modules["run"] = load("_p4_dep_launch3", build.P3/"run.py")
        return build, sys.modules["run"], load("_p4_dep_perf3", build.P3/"perf.py")
    finally:
        sys.path[:] = old_path
        for key, old in previous.items():
            if old is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = old


build, p3, check3 = dependencies()
baseline, require = p3.baseline, check3.require
RUNS = build.ROOT/"runs"
DISC = build.ROOT/"inputs/DATA"
ID = r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}"


def validate(a):
    if not hasattr(a,"suite"):
        a.suite=False
    require(re.fullmatch(ID, a.id), "invalid run ID")
    require(a.route in p3.ROUTES and (a.route=="title" or a.frame>2620),
            "select a frame after the stage warp or use --route title")
    require(1<=a.frame<=10_000_000 and 1<=a.warmup<=100_000 and 1<=a.draws<=100_000
            and 1<=a.seed<=2**32-max(a.warmup,a.draws) and 1<=a.timeout<=3600,
            "invalid frame, draw counts, seed, or watchdog")
    require(a.rate in (1,2) and a.paths in (1,2,4) and a.width in (1280,1920,3840),
            "invalid rendering budget")
    require(0<=a.split<=99 and (a.split or not a.require_dual) and (a.require_dual or not a.flip)
            and a.require_dual is not a.single, "inconsistent dual/split selection")
    require(not a.suite or a.require_dual, "suite requires both GPUs")


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("id")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--single",action="store_true",help="default single-device renderer")
    mode.add_argument("--require-dual",action="store_true")
    p.add_argument("--suite",action="store_true",help="one process, dual then split then full")
    p.add_argument("--route", choices=p3.ROUTES, default="sky")
    p.add_argument("--frame",type=int,default=4000)
    p.add_argument("--width",type=int,choices=(1280,1920,3840),default=3840)
    p.add_argument("--rate",type=int,choices=(1,2),default=1)
    p.add_argument("--paths",type=int,choices=(1,2,4),default=1)
    p.add_argument("--seed",type=int,default=1)
    p.add_argument("--split",type=int,help="upper row percentage, default 0 single / 50 dual")
    p.add_argument("--flip",action="store_true",help="worker receives upper rows")
    p.add_argument("--warmup",type=int,default=300)
    p.add_argument("--draws",type=int,default=1000,help="draws per block, always 3 measured blocks")
    p.add_argument("--timeout",type=int,default=360,help="external watchdog seconds")
    p.add_argument("--audit",action="store_true",help="readback-only run, excluded from speedups")
    a = p.parse_args(argv)
    require(not (a.suite and a.single),"--suite and --single are mutually exclusive")
    a.require_dual |= a.suite
    a.single = not a.require_dual
    if a.split is None:
        a.split = 50 if a.require_dual else 0
    validate(a)
    return a


def recipe(a, out):
    config = baseline.settings(4,a.width).replace(
        "frame_interpolation = true","frame_interpolation = false")
    args = [a.id,"--mode","timing","--disc",str(DISC),"--game",str(build.EXE),
            "--width",str(a.width),"--paths",str(a.paths),"--rate",str(a.rate)]
    if a.route!="title":
        args += ["--new-file","--stage-anywhere",*p3.ROUTES[a.route]]
    script = baseline.parse_args(args)
    command, env = baseline.launch_args(script,out)
    i = command.index("--timeout")
    del command[i:i+2]
    env.update(SB4_P4_FRAME=str(a.frame),SB4_P4_DRAWS=str(a.draws),
               SB4_P4_WARMUP=str(a.warmup),SB4_P4_SEED=str(a.seed),SB4_P2_SPLIT=str(a.split))
    if a.require_dual:
        env.update(SB4_P2_MIRROR="1",SB4_P3="1")
    if a.suite:
        env["SB4_P4_SUITE"]="1"
    if a.flip:
        env["SB4_P3_FLIP"]="1"
    if a.audit:
        env["SB4_P4_AUDIT"]="1"
    return config, command, env, script.stage


def manifest():
    info = check3.read(build.BUILD/"manifest.json")
    require(info["commit"]==build.COMMIT and info["stable_emitters"] is True
            and info["exe"]==build.digest(build.EXE),"P4 executable or source manifest mismatch")
    return info


def launch_status(text, a, stage):
    for bad in ("[crash]", "[p2-error]", "[p3-error]", "[p4-error]", "[p3-inject]",
                "[p2-split-error]", "[p2-readback]", "stopping after the requested time",
                "panicked at","VK_ERROR_DEVICE_LOST","device lost","path tracing is off"):
        require(bad not in text, f"invalid launch marker {bad}")
    check3.check_devices(text,a.require_dual)
    evidence = baseline.trace_report(text)
    cols = ("[p4-trace]","[p4-gpu]","[p4-block]","[p4-complete]","[p4-begin]","[p4-audit]")
    counts = {tag:0 for tag in cols}
    for line in text.splitlines():
        if line.startswith("[p4-"):
            tag = line.partition(" ")[0]
            if tag in counts:
                counts[tag]+=1
    stages=3 if a.suite else 1
    expected = (4 if a.suite else 1+int(a.require_dual))*(a.warmup+3*a.draws)
    if a.suite:
        require(text.count("[p4-suite] ")==text.count("[p4-suite-complete] ")==1 and
                text.count("[p4-stage] ")==text.count("[p4-stage-end] ")==3,
                "suite markers missing or duplicated")
    require(list(counts.values())==[expected,expected,4*stages,stages,stages,stages*int(a.audit)],
            f"incomplete fixed scene or extra work: {counts}, expected {expected} trace and GPU records")
    # Short probes may not reach the stock 240-sample reporting threshold.
    baseline.verify_renderer(dict(evidence,pt_observed=True),a.width)
    require(len(evidence["vulkan"])==1+int(a.require_dual),"unexpected renderer count")
    warp = baseline.warp_report(text,stage)
    if stage:
        name, rest = stage.split(":")
        scenario, when = map(int,rest.split("@f"))
        require(warp["issued"]==[dict(stage=name,frame=when)] and len(warp["selected"])==1
                and warp["selected"][0]["scenario"]==scenario, "wrong or missing stage warp")
    return dict(counts=counts,warp=warp,vulkan=evidence["vulkan"])


def launch(a):
    validate(a)
    out = RUNS/a.id
    out.mkdir(exist_ok=False)
    report = dict(schema="faceship.p4.launch.v1",passed=False,exit_code=None,timeout=False,
                  dual=a.require_dual,audit=a.audit)
    try:
        info = manifest()
        disc = baseline.check_disc(DISC)
        require(disc["game_id"]=="SB4E01" and disc["dol_sha256"]==check3.DOL,"game input mismatch")
        (out/"nand").mkdir()
        config,cmd,env,stage = recipe(a,out)
        (out/"settings.toml").write_text(config,encoding="utf-8")
        baseline.save(out/"plan.json",dict(options=vars(a),settings=config,command=cmd,env=env,
                      input=disc,build=info,exe_sha256=info["exe"]))
        if a.require_dual:
            options=argparse.Namespace(**vars(a),reverse=False,fail_probe=False)
            report["probe"]=p3.preflight(options,out)
        clean={k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
        clean.update(env)
        start=time.monotonic()
        try:
            with (out/"game.log").open("xb") as file:
                done=subprocess.run(cmd,cwd=out,env=clean,stdout=file,stderr=subprocess.STDOUT,
                                    timeout=a.timeout,check=False)
        except subprocess.TimeoutExpired:
            report["timeout"]=True
            raise
        finally:
            report["process_seconds"]=time.monotonic()-start
        report["exit_code"]=done.returncode
        require(done.returncode==0,f"unexpected process exit {done.returncode}")
        require(build.digest(build.EXE)==info["exe"],"executable changed during run")
        text=(out/"game.log").read_text(encoding="utf-8",errors="replace")
        report.update(launch_status(text,a,stage))
        require((out/"frames.csv").stat().st_size>0,"frame log missing")
        report["passed"]=True
    except Exception as exc:
        report["error"]=str(exc)
        raise
    finally:
        report["digests"]={p.name:build.digest(p) for p in out.iterdir() if p.is_file()}
        baseline.save(out/"report.json",report)
    print("Launch completed. Validate fixed work with perf.py.",out/"report.json")


if __name__=="__main__":
    try:
        launch(parse(sys.argv[1:]))
    except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as exc:
        sys.exit(f"FAIL: {exc}")
