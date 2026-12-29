"""P4.1 fixed-work benchmark. Use live.py for interactive play."""
import argparse
import importlib.util
import os
from pathlib import Path
import re
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
MODES = ("serial", "primary", "both")
SCHEMA = "faceship.p41.bench.launch.v1"


def load_module(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


paths = sys.path.copy()
try:
    build = load_module("_p41_bench_build", HERE / "build.py")
    scan = load_module("_p41_scan_helpers", build.P4 / "scan.py")
finally:
    sys.path[:] = paths

# These are private importlib instances. Reuse P4's recipe and P3 preflight
# without changing any prior source or dispatching a prior executable.
launch = scan.launch
launch.build = build
require = scan.require
old = scan.perf.old
baseline = launch.baseline
RUNS = build.ROOT / "runs"


def validate(a):
    launch.validate(a)
    require(a.require_dual and not a.single and not a.suite and not a.flip, "P4.1 needs normal-direction dual startup")
    require(isinstance(a.modes, list) and 0 < len(a.modes) == len(set(a.modes))
            and all(name in MODES for name in a.modes), "select distinct transfer modes")
    require(type(a.audit) is bool and type(a.full) is bool, "invalid audit or full flag")


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("id")
    parser.add_argument("--modes", nargs="+", choices=MODES, default=list(MODES))
    parser.add_argument("--route", choices=launch.p3.ROUTES, default="sky")
    for key, default in dict(width=3840, frame=4000, paths=4, rate=1, split=62, seed=1,
                             warmup=300, draws=1000, timeout=900).items():
        parser.add_argument("--" + key, type=int, default=default)
    parser.add_argument("--audit", action="store_true", help="separate readback of one draw per mode")
    full = parser.add_mutually_exclusive_group()
    full.add_argument("--full", action="store_true", help="also measure an unpartitioned single GPU")
    full.add_argument("--no-full", dest="full", action="store_false")
    parser.set_defaults(full=False, require_dual=True, single=False, flip=False, suite=False)
    a = parser.parse_args(argv)
    validate(a)
    return a


def recipe(a, folder):
    config, command, env, stage = launch.recipe(a, folder)
    env.update(SB4_P41_BENCH="1", SB4_P41_MODE="both", SB4_P41_MODES=",".join(a.modes),
               SB4_P41_FULL=str(int(a.full)))
    return config, command, env, stage


def order(a):
    return [*a.modes, "split", *(["full"] if a.full else [])]


def status(text, a, stage):
    faults = ("[crash]", "[p2-error]", "[p3-error]", "[p4-error]", "[p41-error]",
              "[p2-split-error]", "[p2-readback]", "[p3-inject]", "[p4-suite]", "[p4-sweep]",
              "stopping after the requested time", "panicked at", "VK_ERROR_DEVICE_LOST",
              "device lost", "path tracing is off")
    require(not any(token in text for token in faults), "renderer or benchmark failure in game.log")
    old.check_devices(text, True)
    renderer = baseline.trace_report(text)
    baseline.verify_renderer(dict(renderer, pt_observed="[p4-trace]" in text), a.width)
    require(len(renderer["vulkan"]) == 2 and renderer["vulkan"][0]["present"] == "None"
            and renderer["vulkan"][1]["present"] in ("Some(MAILBOX)", "Some(IMMEDIATE)"),
            "unexpected Vulkan presentation")
    n = len(order(a))
    expected = (n + len(a.modes)) * (a.warmup + 3*a.draws)
    counts = {"[p41-begin]": 1, "[p41-stage]": n, "[p41-stage-end]": n,
              "[p41-complete]": 1, "[p4-stage]": n, "[p4-stage-end]": n,
              "[p4-trace]": expected, "[p4-gpu]": expected, "[p4-block]": 4*n,
              "[p4-begin]": n, "[p4-complete]": n, "[p4-audit]": n if a.audit else 0}
    for key, count in counts.items():
        require(text.count(key+" ") == count, f"invalid {key} count, expected {count}")
    warp = baseline.warp_report(text, stage)
    if stage:
        name, rest = stage.split(":")
        scenario, when = map(int, rest.split("@f"))
        require(warp["issued"] == [dict(stage=name, frame=when)] and len(warp["selected"]) == 1
                and warp["selected"][0]["scenario"] == scenario, "stage warp mismatch")
    return dict(counts=counts, warp=warp, vulkan=renderer["vulkan"])


def run(a):
    validate(a)
    folder = RUNS / a.id
    folder.mkdir(exist_ok=False)
    report = dict(schema=SCHEMA, passed=False, timeout=False, exit_code=None, dual=True, audit=a.audit)
    try:
        manifest = launch.manifest()
        disc = baseline.check_disc(launch.DISC)
        require(disc == dict(game_id="SB4E01", entry="0x80004050", dol_sha256=old.DOL), "wrong input")
        (folder/"nand").mkdir()
        config, command, env, stage = recipe(a, folder)
        (folder/"settings.toml").write_text(config, encoding="utf-8")
        baseline.save(folder/"plan.json", dict(options=vars(a), build=manifest, input=disc,
                      exe_sha256=manifest["exe"], command=command, settings=config, env=env))
        report["probe"] = launch.p3.preflight(argparse.Namespace(**vars(a), reverse=False, fail_probe=False), folder)
        clean = {k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
        clean.update(env)
        start = time.monotonic()
        try:
            with (folder/"game.log").open("xb") as stream:
                proc = subprocess.run(command, cwd=folder, env=clean, stdout=stream, stderr=subprocess.STDOUT,
                                      timeout=a.timeout, check=False)
        except subprocess.TimeoutExpired:
            report["timeout"] = True
            raise
        finally:
            report["process_seconds"] = time.monotonic()-start
        report["exit_code"] = proc.returncode
        require(proc.returncode == 0, f"unexpected exit {proc.returncode}")
        require(build.digest(build.EXE) == manifest["exe"], "benchmark binary changed during execution")
        report.update(status((folder/"game.log").read_text(encoding="utf-8", errors="replace"), a, stage))
        require((folder/"frames.csv").stat().st_size > 0, "missing frame log")
        report["passed"] = True
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        report["digests"] = {p.name:build.digest(p) for p in folder.iterdir() if p.is_file()}
        baseline.save(folder/"report.json", report)
    print(f"Launch completed. Verify with python -B -X utf8 tools/p41/perf.py {a.id}")


if __name__ == "__main__":
    try:
        run(parse(sys.argv[1:]))
    except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.TimeoutExpired) as error:
        sys.exit(f"FAIL: {error}")
