"""Launch one isolated P2 acceptance run, with unchanged P0 device and game inputs."""
import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from build import BUILD, EXE, ROOT, digest

spec = importlib.util.spec_from_file_location("baseline", ROOT / "tools/baseline/run.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)
ROUTES = {
    "title": [],
    "sky": "--stage IslandFleetGalaxy:1@f2620 --press A@f3000 --press A@f3180 --press A@f3360 --press A@f3540 --press A@f3720".split(),
    "hub": "--stage MarioFaceShipGalaxy:1@f2620 --stick=-0.5,-0.5@f3639 --press A@f3651 --stick 0,0@f3892".split(),
    "cove": "--stage StarCreekGalaxy:1@f2620 --stick 0,1@f3850 --hold Z:360@f4030".split(),
    "lava": "--stage KachikochiLavaGalaxy:1@f2620".split(),
}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("id")
    p.add_argument("--route", choices=ROUTES, default="sky")
    p.add_argument("--width", type=int, choices=[1280, 1920, 3840], default=1280)
    p.add_argument("--rate", type=int, choices=[1, 2], default=1)
    p.add_argument("--paths", type=int, choices=[1, 2, 4], default=1)
    p.add_argument("--seconds", type=int, default=82)
    p.add_argument("--split", type=int, default=50)
    p.add_argument("--mirror", action="store_true")
    p.add_argument("--no-interpolation", action="store_true", help="fixed capture cadence for sparse checks")
    p.add_argument("--frames", type=int, nargs="+")
    args = p.parse_args()
    if not 0 <= args.split < 100 or args.frames and (min(args.frames) < 1 or args.split == 0):
        p.error("invalid split or selected frames")
    cfg = json.loads((BUILD / "manifest.json").read_text())
    if digest(EXE) != cfg["exe"]:
        raise ValueError("P2 binary differs from build manifest")
    argv = [args.id, "--disc", str(ROOT / "inputs/DATA"), "--game", str(EXE),
            "--width", str(args.width), "--seconds", str(args.seconds), "--rate", str(args.rate),
            "--paths", str(args.paths), "--mode", "timing"]
    if args.route != "title":
        argv.extend(["--new-file", "--stage-anywhere", *ROUTES[args.route]])
    a = baseline.parse_args(argv)
    game_input = baseline.check_disc(a.disc)
    if game_input["dol_sha256"] != "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281":
        raise ValueError("unexpected game input")
    out = ROOT / "runs" / a.id
    out.mkdir(exist_ok=False)
    (out / "nand").mkdir()
    (out / "p2").mkdir()
    cmd, flags = baseline.launch_args(a, out)
    flags["SB4_P2_SPLIT"] = str(args.split)
    if args.mirror:
        flags["SB4_P2_MIRROR"] = "1"
    if args.frames:
        flags["SB4_P2_FRAMES"] = ",".join(map(str, sorted(set(args.frames))))
        need = args.width ** 2 * 64 * len(args.frames) * (2 if args.mirror else 1)
        if shutil.disk_usage(out).free < need + 4_000_000_000:
            raise OSError("insufficient free disk for selected frames")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SB4_")}
    env.update(flags)
    config = baseline.settings(a.bounces, a.width)
    if args.no_interpolation:
        config = config.replace("frame_interpolation = true", "frame_interpolation = false")
    (out / "settings.toml").write_text(config, encoding="utf-8")
    baseline.save(out / "plan.json", dict(command=cmd, env=flags, input=game_input,
                  settings=config, exe_sha256=cfg["exe"], build=cfg, options=vars(args)))
    result = {"mode": "timing", "passed": False}
    log = out / "game.log"
    try:
        with log.open("wb") as stream:
            proc = subprocess.run(cmd, cwd=out, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                  timeout=args.seconds+60, check=False)
        result["exit_code"] = proc.returncode
        data = log.read_text(encoding="utf-8", errors="replace")
        result.update(baseline.trace_report(data))
        result["warp"] = baseline.warp_report(data, a.stage)
        baseline.verify_stop(proc.returncode, data)
        baseline.verify_renderer(result, a.width)
        if a.stage and (not any(w["stage"] == a.stage.split(":")[0] for w in result["warp"]["issued"])
                        or not any(w["scenario"] == 1 for w in result["warp"]["selected"])):
            raise ValueError("stage not selected")
        result["window"] = baseline.summarize_rows(out / "frames.csv", 0)
        if digest(EXE) != cfg["exe"]:
            raise ValueError("P2 binary changed during run")
        result["passed"] = True
    except Exception as exc:
        result["error"] = str(exc)
        raise
    finally:
        baseline.save(out / "report.json", result)
    print("Process and PT checks passed. Check P2 data separately.", out)


if __name__ == "__main__":
    main()
