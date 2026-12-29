"""FaceShip v1.1.4 native-resolution baseline. Python 3.10+, standard library."""
import argparse
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"
GPU = "NVIDIA GeForce RTX 5090"
NEW_PRESSES = "A@f530 B@f530 LEFT@f770 RIGHT@f830 A@f890 RIGHT@f1070 A@f1130 A@f1440 A@f1560 A@f1860 A@f2300 A@f2600".split()
NEW_POINTS = "-0.55,-0.33@f1380 0.28,0.6@f1500 0.5,0.78@f1800".split()
GAME_IDS = {b"SB4E01", b"SB4P01", b"SB4J01", b"SB4W01"}
PASSES = ("corners parts scene materials sky direct layer bounce temporal "
          "filter0 filter1 filter2 filter3 finish denoise").split()


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def head(path, length):
    with path.open("rb") as stream:
        return stream.read(length)


def check_disc(disc):
    """Check only file structure and headers. Final compatibility is checked by FaceShip."""
    dol = disc / "sys/main.dol"
    if not dol.is_file():
        for main in (disc / "exefs/main", disc / "main", disc):
            if main.is_file() and head(main, 4) == b"NSO0":
                raise ValueError("NSO0 是 Switch 程序。FaceShip 需要 Wii 版 sys/main.dol 和 files。")
        raise ValueError("找不到 Wii 版 sys/main.dol，请指定含 sys 和 files 的解包目录。")
    header = head(dol, 256)
    if header.startswith(b"NSO0"):
        raise ValueError("NSO0 是 Switch 程序，不能用作 Wii 的 main.dol。")
    if len(header) < 256:
        raise ValueError("main.dol 文件头不完整。")
    words = struct.unpack(">64I", header)
    entry, length, contains_entry = words[56], dol.stat().st_size, False
    for i in range(18):
        offset, address, size = words[i], words[18 + i], words[36 + i]
        if not size:
            continue
        if offset < 256 or offset + size > length or not 0x80000000 <= address < 0x81800000:
            raise ValueError(f"main.dol 第 {i} 段地址或长度无效。")
        contains_entry |= i < 7 and address <= entry < address + size
    if not contains_entry:
        raise ValueError("main.dol 入口不在代码段内。")
    system = disc / "sys"
    for name in ("boot.bin", "bi2.bin", "fst.bin"):
        if not (system / name).is_file() or not (system / name).stat().st_size:
            raise ValueError(f"缺少 sys/{name} 或文件为空。")
    boot = head(system / "boot.bin", 32)
    if len(boot) < 32 or boot[:6] not in GAME_IDS or boot[24:28] != bytes.fromhex("5D1C9EA3"):
        raise ValueError("boot.bin 的 Wii 标记或 FaceShip v1.1.4 游戏 ID 无效。")
    stages = disc / "files/StageData"
    if not stages.is_dir() or not any(stages.iterdir()):
        raise ValueError("缺少 Wii 版 files/StageData 内容。")
    return {"game_id": boot[:6].decode(), "dol_sha256": sha256(dol), "entry": hex(entry)}


def trace_report(log):
    # trace.rs converts microseconds to milliseconds before printing. Each line
    # aggregates 240 successful timestamp reads, not 240 rows of the frame CSV.
    blocks, switches = [], []
    for line in log.splitlines():
        if line.startswith("[trace] card's time (ms, medians):"):
            values = line.split(":", 1)[1].split()
            if values[::2] != PASSES or len(values) != len(PASSES) * 2:
                raise ValueError("追踪计时输出格式不符。")
            timings = dict(zip(PASSES, map(float, values[1::2])))
            if any(not math.isfinite(x) or x < 0 for x in timings.values()):
                raise ValueError("追踪分项计时无效。")
            blocks.append(timings)
        change = re.fullmatch(r"\[trace\] frame (\d+): (not )?traced from here on", line)
        if change:
            switches.append({"game_frame": int(change[1]), "active": change[2] is None})
    errors = [s for s in log.splitlines() if "[render] path tracing is off" in s
              or "[render] path tracing off" in s or "no room for an internal resolution" in s]
    renderers = [{"gpu": gpu, "width": int(w), "height": int(h), "msaa": int(samples),
                  "present": mode}
                 for gpu, w, h, samples, mode in re.findall(
                     r"\[render\] Vulkan on (.+?), picture [\d.]+:1, internal resolution "
                     r"(\d+)x(\d+), (\d+)x MSAA, presenting ([^\r\n]+)", log)]
    return {"pt_switches": switches, "pt_errors": errors, "timer_blocks_ms": blocks,
            "completed_timer_samples_min": 240 * len(blocks),
            "pt_observed": any(x["active"] for x in switches) or bool(blocks),
            "vulkan": renderers}


def verify_renderer(result, width):
    if not result["vulkan"] or result["pt_errors"] or not result["pt_observed"]:
        raise ValueError("Vulkan 初始化或 PT 生效检查失败，请查看 game.log。")
    for renderer in result["vulkan"]:
        if renderer["gpu"] != GPU:
            raise ValueError(f"GPU 不符，实际为 {renderer['gpu']}。")
        if (renderer["width"], renderer["height"], renderer["msaa"]) != (width, width * 9 // 16, 1):
            raise ValueError("实际内部尺寸或 MSAA 不符。")


def verify_stop(exit_code, log):
    # game/app/src/main.rs::on_attention acknowledges the requested --timeout
    # with status 2. Status 3 means the guest did not respond for three seconds.
    if exit_code != 2 or "stopping after the requested time" not in log.splitlines():
        raise ValueError(f"未按计划定时结束，游戏进程退出码 {exit_code}。")


def warp_report(log, stage):
    lines = [line for line in log.splitlines() if line.startswith("[warp]")]
    asked = re.findall(r"\[warp\] asked for (\w+) at frame (\d+)", log)
    chosen = re.findall(r"\[warp\] scenario (\d+) chosen (\d+) frames after", log)
    return {"requested": stage, "log": lines,
            "issued": [{"stage": name, "frame": int(frame)} for name, frame in asked],
            "selected": [{"scenario": int(n), "after": int(delta)} for n, delta in chosen],
            "scene_confirmed": False}


def summarize_rows(path, skip):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    shown = [r for r in rows if r["shown"] == "1"][skip:]
    if not shown or any(r["shown"] not in ("0", "1") for r in rows):
        raise ValueError("有效显示帧不足或 shown 列无效。")
    result = {"frame_log_rows": len(rows), "shown_warmup_skipped": skip,
              "shown_after_skip": len(shown),
              "game_frame_range": [int(r["game_frame"]) for r in (shown[0], shown[-1])],
              "blended_after_skip": sum(int(r["blended"]) for r in shown)}
    for key in ("cpu_us", "gpu_us", "present_us", "wait_us"):
        ms = sorted(int(r[key]) / 1000 for r in shown if r[key] != "")
        if not ms or ms[0] < 0:
            raise ValueError(f"{key} 缺少有效时间戳。")
        result[key[:-3] + "_ms"] = {
            "n": len(ms), "mean": sum(ms) / len(ms),
            **{f"p{p}": ms[math.ceil(p * len(ms) / 100) - 1] for p in (50, 95, 99)}}
    elapsed = int(shown[-1]["end_us"]) - int(shown[0]["start_us"])
    if elapsed <= 0:
        raise ValueError("显示帧时段无效。")
    result["shown_per_second"] = len(shown) * 1_000_000 / elapsed
    return result


def settings(bounces, width=1280):
    resolution = "2160p" if width == 3840 else "scale"
    return f"""version = 6
[play]
discord_status = false
[display]
hdr = false
[graphics]
gpu = "{GPU}"
path_tracing = true
path_tracing_bounces = {bounces}
ray_reconstruction = false
upscaler = "off"
frame_generation = "off"
frame_interpolation = true
internal_resolution = "{resolution}"
internal_scale = 1.0
framerate_cap = "uncapped"
vsync = "off"
msaa = 1
hd_textures = false
"""


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("id", help="Unique runs/ directory name")
    parser.add_argument("--disc", required=True, type=Path)
    parser.add_argument("--game", type=Path)
    parser.add_argument("--mode", choices=["check", "timing", "capture"], default="check")
    parser.add_argument("--seconds", type=int, default=25)
    parser.add_argument("--width", type=int, choices=[1280, 1920, 3840], default=1280)
    parser.add_argument("--rate", type=int, choices=[1, 2], default=2)
    parser.add_argument("--paths", type=int, choices=range(1, 5), default=1)
    parser.add_argument("--bounces", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--skip-shown", type=int, default=0)
    parser.add_argument("--dump-from", type=int, default=0)
    parser.add_argument("--dump-every", type=int, default=120)
    parser.add_argument("--dump-to", type=int, default=1200)
    parser.add_argument("--nand-seed", type=Path, help="Copy a private save tree for this run")
    parser.add_argument("--stage")
    parser.add_argument("--stage-anywhere", action="store_true")
    parser.add_argument("--new-file", action="store_true")
    parser.add_argument("--control", action="store_true", help="Enable control.txt during capture only")
    for option in ("press", "hold", "point", "stick"):
        parser.add_argument("--" + option, action="append", default=[])
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}", args.id):
        parser.error("invalid run ID")
    if args.mode != "check" and not args.game:
        parser.error("--game is required for timing or capture")
    if args.seconds <= 0 or args.skip_shown < 0 or args.dump_every < 1 or not 0 <= args.dump_from <= args.dump_to:
        parser.error("invalid capture interval, warm-up, or timeout")
    if args.mode != "capture" and any(v.split("=")[0].startswith("--dump-") for v in argv):
        parser.error("--dump-* requires --mode capture")
    if args.control and args.mode != "capture":
        parser.error("--control requires --mode capture")
    if args.new_file and args.nand_seed:
        parser.error("--new-file requires an empty NAND")
    if args.stage and not (args.nand_seed or args.stage_anywhere):
        parser.error("--stage requires --nand-seed with hub access or --stage-anywhere")
    if args.new_file:
        args.press = NEW_PRESSES + args.press
        args.point = NEW_POINTS + args.point
    return args


def launch_args(a, out):
    # Keep decorated windows within the desktop. At 4K FaceShip uses fixed
    # internal lines and the explicit aspect ratio, independent of presentation.
    window = min(a.width, 1920)
    command = [str(a.game.resolve()), "--disc", str(a.disc.resolve()), "--nand", str(out / "nand"),
               "--settings", str(out / "settings.toml"), "--window", f"{window}x{window * 9 // 16}",
               "--timeout", str(a.seconds), "--mute", "--no-mods", "--overlay", "off", "--background"]
    if a.width == 3840:
        command.extend(["--aspect", "16:9"])
    if a.stage:
        command.extend(["--stage", a.stage])
    for opt in ("press", "hold", "point", "stick"):
        for value in getattr(a, opt):
            command.extend(["--" + opt, value])
    if not any((a.press, a.hold, a.point, a.stick)):
        command.extend(["--stick", "0,0@f0"])  # Disable live keyboard and gamepad input.
    env = {"SB4_PT_RATE": str(a.rate), "SB4_PT_PATHS": str(a.paths),
           "SB4_PT_DENOISE": "1"}
    if a.stage_anywhere:
        env["SB4_STAGE_ANYWHERE"] = "1"
    if a.control:
        env["SB4_CTL"] = str(out / "control.txt")
    if a.mode == "timing":
        command.extend(["--frame-log", str(out / "frames.csv")])
        env["SB4_TRACE_TIMER"] = "1"
    else:
        env["SB4_PT_LOG"] = "1"
        command.extend(["--dump-frames", str(out / "images"), "--dump-from", str(a.dump_from),
                        "--dump-to", str(a.dump_to), "--dump-every", str(a.dump_every)])
    return command, env


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run(a):
    out = RUNS / a.id
    out.mkdir(parents=True, exist_ok=False)
    result = {"mode": a.mode, "passed": False}
    try:
        result["input"] = check_disc(a.disc)
        if a.mode == "check":
            result["passed"] = True
            return
        if not a.game.is_file() or a.game.name.lower() != "sb4-game.exe":
            raise ValueError("缺少构建好的 sb4-game.exe。")
        if a.nand_seed:
            seed = a.nand_seed.resolve()
            if out.resolve().is_relative_to(seed):
                raise ValueError("存档来源不能包含本次运行目录。")
            shutil.copytree(seed, out / "nand")
        else:
            (out / "nand").mkdir()
        if a.mode == "capture":
            (out / "images").mkdir()
        if a.control:
            (out / "control.txt").touch()
        command, flags = launch_args(a, out)
        environment = {k: v for k, v in os.environ.items() if not k.upper().startswith("SB4_")}
        environment.update(flags)
        config = settings(a.bounces, a.width)
        (out / "settings.toml").write_text(config, encoding="utf-8")
        save(out / "plan.json", {"command": command, "env": flags, "settings": config,
                                  "exe_sha256": sha256(a.game), "input": result["input"]})
        log = out / "game.log"
        with log.open("wb") as stream:
            done = subprocess.run(command, cwd=out, env=environment, timeout=a.seconds + 90,
                                  stdout=stream, stderr=subprocess.STDOUT, check=False)
        result["exit_code"] = done.returncode
        text = log.read_text(encoding="utf-8", errors="replace")
        result.update(trace_report(text))
        result["warp"] = warp_report(text, a.stage)
        verify_stop(done.returncode, text)
        result["requested_stop"] = True
        verify_renderer(result, a.width)
        if a.mode == "timing":
            result["window"] = summarize_rows(out / "frames.csv", a.skip_shown)
            if not any(block["bounce"] > 0 for block in result["timer_blocks_ms"]):
                raise ValueError("无完整有效的 240 个追踪样本。请延长运行或调整输入路线。")
        else:
            result["image_sha256"] = {p.name: sha256(p) for p in sorted((out / "images").glob("*.png"))}
            if not result["image_sha256"]:
                raise ValueError("没有采集到 PNG。")
        result["passed"] = True
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as exc:
        result["error"] = str(exc)
        raise
    finally:
        save(out / "report.json", result)


if __name__ == "__main__":
    args = parse_args(sys.argv[1:])
    try:
        run(args)
    except (ValueError, KeyError, OSError, subprocess.TimeoutExpired) as error:
        sys.exit(f"FAIL {args.id}: {error}")
    print(RUNS / args.id / "report.json")
