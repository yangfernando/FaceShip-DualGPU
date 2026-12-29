"""Reproduce the 4K p0-sky-img-02 capture against P2 or the stock build."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("baseline", ROOT / "tools/baseline/run.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)
SOURCE = "p0-sky-img-02"
STOCK_HASH = "01b3758f948a416e9e23d0fd3acb8a15f0c9747c253cc437353ddf43616b3fa0"
DOL_HASH = "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281"
FRAMES = range(3240, 4321, 180)


def parse(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("id")
    parser.add_argument("--stock", action="store_true")
    parser.add_argument("--split", type=int, help="P2 upper share, 0 for full frame, default 50")
    parser.add_argument("--mirror", action="store_true")
    parser.add_argument("--rate", type=int, choices=[1, 2], default=2)
    parser.add_argument("--seconds", type=int, default=76)
    parser.add_argument("--dry-run", action="store_true", help="Validate and print the plan only")
    opts = parser.parse_args(argv)
    if opts.stock and (opts.mirror or opts.split is not None):
        parser.error("--stock is mutually exclusive with --mirror and --split")
    if not opts.stock:
        opts.split = 50 if opts.split is None else opts.split
        if not 0 <= opts.split < 100:
            parser.error("--split must be in 0..99")
    return opts


def prepare(opts):
    exe = ROOT / ("build/p0/stock/release/sb4-game.exe" if opts.stock
                  else "build/p2/target/release/sb4-game.exe")
    argv = [opts.id, "--disc", str(ROOT / "inputs/DATA"), "--game", str(exe), "--mode", "capture",
            "--width", "3840", "--paths", "1", "--bounces", "4", "--rate", str(opts.rate),
            "--seconds", str(opts.seconds), "--new-file", "--stage-anywhere",
            "--stage", "IslandFleetGalaxy:1@f2620", "--dump-from", "3240", "--dump-to", "4320",
            "--dump-every", "180"]
    for frame in range(3000, 3721, 180):
        argv.extend(["--press", f"A@f{frame}"])
    args = baseline.parse_args(argv)
    out = ROOT / "runs" / args.id
    cmd, flags = baseline.launch_args(args, out)
    config = baseline.settings(args.bounces, args.width)
    disc = baseline.check_disc(args.disc)
    if disc["dol_sha256"] != DOL_HASH:
        raise ValueError("Unexpected Wii input")
    build = ({"exe": STOCK_HASH} if opts.stock else
             json.loads((ROOT / "build/p2/manifest.json").read_text(encoding="utf-8-sig")))
    if baseline.sha256(exe) != build["exe"]:
        raise ValueError("Unexpected executable digest")
    if not opts.stock:
        flags["SB4_P2_SPLIT"] = str(opts.split)
        if opts.mirror:
            flags["SB4_P2_MIRROR"] = "1"
    return out, dict(command=cmd, env=flags, input=disc, settings=config, exe_sha256=build["exe"],
                     build=build, options=vars(opts), reference=SOURCE,
                     reference_rate_matches=opts.rate == 2, expected_frames=list(FRAMES))


def verify_images(out):
    images = sorted((out / "images").glob("*.png"))
    hashes = {p.name: baseline.sha256(p) for p in images}
    sizes = {}
    for path in images:
        header = baseline.head(path, 24)
        if len(header) != 24 or not header.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError(f"Bad PNG: {path.name}")
        sizes[path.name] = list(struct.unpack_from(">II", header, 16))
    return hashes, sizes


def verify_run(result, plan, log):
    baseline.verify_stop(result["exit_code"], log)
    result["requested_stop"] = True
    baseline.verify_renderer(result, 3840)
    if result["timer_blocks_ms"] or "[p2-error]" in log or "[p2-split-error]" in log:
        raise ValueError("Unexpected timing or P2 error")
    warp = result["warp"]
    if (warp["issued"] != [{"stage": "IslandFleetGalaxy", "frame": 2620}]
            or [s["scenario"] for s in warp["selected"]] != [1]):
        raise ValueError("Unexpected stage request or selection")
    if set(result["image_sha256"]) != {f"frame-{f:06d}.png" for f in FRAMES}:
        raise ValueError("Missing or unexpected captures")
    if any(size != [3840, 2160] for size in result["image_sizes"].values()):
        raise ValueError("Unexpected capture dimensions")
    opts = plan["options"]
    if opts["mirror"] and ("[p2-mirror] ready" not in log or "[p2-mirror] complete" not in log):
        raise ValueError("Missing worker evidence")
    if opts["split"]:
        roles = set()
        for line in log.splitlines():
            if not line.startswith("[p2-split] "):
                continue
            fields = dict(re.findall(r"(\w+)=([^ ]+)", line))
            height = int(fields["height"])
            cut = min(height - 1, max(1, height * opts["split"] // 100))
            if (fields["audit"] != "0" or fields["paths"] != "1" or int(fields["split"]) != cut
                    or int(fields["rate"]) != opts["rate"]):
                raise ValueError("Unexpected split, readback or path budget")
            roles.add(int(fields["worker"]))
        if roles != ({0, 1} if opts["mirror"] else {0}):
            raise ValueError("Requested split or adapter count not observed")


def execute(out, plan):
    out.mkdir(exist_ok=False)
    (out / "nand").mkdir()
    (out / "images").mkdir()
    (out / "settings.toml").write_text(plan["settings"], encoding="utf-8")
    baseline.save(out / "plan.json", plan)
    result = {"mode": "capture", "passed": False, "input": plan["input"]}
    try:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SB4_")}
        env.update(plan["env"])
        with (out / "game.log").open("wb") as stream:
            done = subprocess.run(plan["command"], cwd=out, env=env, stdout=stream,
                                  stderr=subprocess.STDOUT, timeout=plan["options"]["seconds"] + 90)
        result["exit_code"] = done.returncode
        text = (out / "game.log").read_text(encoding="utf-8", errors="replace")
        result.update(baseline.trace_report(text))
        result["warp"] = baseline.warp_report(text, "IslandFleetGalaxy:1@f2620")
        result["image_sha256"], result["image_sizes"] = verify_images(out)
        verify_run(result, plan, text)
        if (out / "frames.csv").exists() or any((out / "p2").glob("*.bin")):
            raise ValueError("Unexpected measurement or binary capture")
        if baseline.sha256(Path(plan["command"][0])) != plan["exe_sha256"]:
            raise ValueError("Executable changed during capture")
        result["passed"] = True
    except Exception as error:
        result["error"] = str(error)
        raise
    finally:
        baseline.save(out / "report.json", result)


if __name__ == "__main__":
    try:
        options = parse(sys.argv[1:])
        folder, data = prepare(options)
        if options.dry_run:
            print(json.dumps(data, indent=2))
        else:
            execute(folder, data)
            print(folder / "report.json")
    except (ValueError, KeyError, OSError, subprocess.SubprocessError) as error:
        sys.exit(f"FAIL: {error}")
