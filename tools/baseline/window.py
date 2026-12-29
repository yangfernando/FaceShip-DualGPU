"""Read-only stock timing analysis. Example: window.py p0-sky-4k-02 3600-4200 [--blocks]."""

import argparse
import csv
import json
import re
import statistics
import sys
from pathlib import Path

import run


def require(ok, message):
    if not ok:
        raise ValueError(message)


def option(command, key):
    return command[command.index(key) + 1] if key in command else None


def resolution(plan):
    command, settings = plan["command"], plan["settings"]
    window = option(command, "--window")
    require("--frame-log" in command and "--scale" not in command and "--dump-frames" not in command
            and plan["env"].get("SB4_TRACE_TIMER") == "1", "需要原版计时计划")
    if 'internal_resolution = "2160p"' in settings.splitlines():
        require(window == "1920x1080" and option(command, "--aspect") == "16:9", "固定 4K 窗口配置不符")
        return 3840
    require('internal_resolution = "scale"' in settings.splitlines()
            and "internal_scale = 1.0" in settings.splitlines()
            and window in ("1280x720", "1920x1080", "3840x2160"), "无法核对原生尺寸")
    return int(window.split("x")[0])


def distribution(values):
    times = sorted(v / 1000 for v in values if v is not None)
    if not times:
        return {"n": 0}
    return {"n": len(times), "mean": statistics.fmean(times),
            **{f"p{q}": times[(len(times) * q - 1) // 100] for q in (50, 95, 99)}}


def read_frames(path):
    keys = "game_frame start_us end_us shown blended cpu_us gpu_us wait_us present_us blend_us".split()
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for item in csv.DictReader(stream):
            row = {k: (None if k == "gpu_us" and item[k] == "" else int(item[k])) for k in keys}
            require(all(v is None or v >= 0 for v in row.values())
                    and row["shown"] in (0, 1) and row["blended"] in (0, 1)
                    and row["start_us"] <= row["end_us"], "帧字段无效")
            require(not rows or row["start_us"] >= rows[-1]["start_us"], "帧日志时序倒退")
            rows.append(row)
    return rows


def summarize(rows, span, pixels):
    require(re.fullmatch(r"[0-9]+-[0-9]+", span), "区间应为 3600-4200 等闭区间")
    lo, hi = map(int, span.split("-"))
    require(lo <= hi, "区间起点晚于终点")
    selected = [r for r in rows if lo <= r["game_frame"] <= hi]
    shown = [r for r in selected if r["shown"]]
    require(shown, f"{span} 无呈现记录")
    elapsed = (shown[-1]["end_us"] - shown[0]["start_us"]) / 1e6
    require(elapsed > 0, "区间耗时无效")
    unique = {r["game_frame"] for r in shown}
    all_ids = {r["game_frame"] for r in selected}
    timed = [r for r in shown if r["gpu_us"] is not None]
    timings = {f"{s}_ms": distribution(r[f"{s}_us"] for r in shown)
               for s in ("cpu", "gpu", "wait", "present", "blend")}
    return dict(requested=[lo, hi], observed_shown=[min(unique), max(unique)],
                rows=len(selected), shown=len(shown), blended_shown=sum(r["blended"] for r in shown),
                unique_game_frames=len(all_ids), unique_shown_game_frames=len(unique),
                missing_game_frames=hi-lo+1-len(all_ids), unshown_game_frames=len(all_ids-unique),
                seconds=elapsed, shown_per_second=len(shown)/elapsed,
                unique_shown_game_frames_per_second=len(unique)/elapsed,
                nominal_internal_pixels_per_shown=pixels, nominal_shown_pixels=pixels*len(shown),
                nominal_shown_megapixels_per_second=pixels*len(shown)/elapsed/1e6,
                nominal_pixels_with_gpu_sample=pixels*len(timed), gpu_sample_fraction=len(timed)/len(shown),
                game_frames_with_shown_gpu_sample=len({r["game_frame"] for r in timed}), **timings)


def trace_groups(log, blocks, details):
    lines = list(enumerate(log.splitlines(), 1))
    inputs = [(i, s) for i, s in lines if s.startswith("[input] scripted ")]
    last = inputs[-1][0] if inputs else None
    events = [{"line": i, "event": s} for i, s in lines if s.startswith("[warp]") or i == last]
    positions = [i for i, s in lines if s.startswith("[trace] card's time (ms, medians):")]
    require(len(positions) == len(blocks) and any(b["bounce"] > 0 for b in blocks), "缺少有效追踪计时块")
    grouped = {"before_last_input": [], "after_last_input": []} if last else {"no_scripted_input": []}
    for pos, block in zip(positions, blocks):
        key = ("before_last_input" if pos < last else "after_last_input") if last else "no_scripted_input"
        grouped[key].append((pos, block))
    result = {}
    for key, pairs in grouped.items():
        result[key] = {"blocks": len(pairs), "samples": 240*len(pairs),
                       "median_of_block_medians_ms": {p: statistics.median(v[p] for _, v in pairs)
                                                      for p in run.PASSES} if pairs else {}}
        if details:
            result[key]["block_medians_ms"] = [{"line": i, **v} for i, v in pairs]
    return {"events": events, "complete_blocks": len(blocks), "samples_per_block": 240,
            "by_log_order": result, "aligned_to_csv": False}


def analyze(folder, spans, details=False):
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    require(report.get("mode") == "timing" and report.get("passed") is True,
            f"拒绝未通过的计时记录 {folder.name}。{report.get('error', '')}")
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
    width = resolution(plan)
    log = (folder / "game.log").read_text(encoding="utf-8", errors="replace")
    run.verify_stop(report["exit_code"], log)
    trace = run.trace_report(log)
    run.verify_renderer(trace, width)
    require(all(report.get(k) == v for k, v in trace.items()), "报告与原始 PT 日志不符")
    rows = read_frames(folder / "frames.csv")
    require(len(rows) == report["window"]["frame_log_rows"], "CSV 行数与原始报告不符")
    renderer = trace["vulkan"][-1]
    pixels = renderer["width"] * renderer["height"]
    return {"id": folder.name, "renderer": renderer, "window_size": option(plan["command"], "--window"),
            "windows": [summarize(rows, span, pixels) for span in spans],
            "trace_whole_run": trace_groups(log, trace["timer_blocks_ms"], details),
            "notes": [
                "game_frame 为闭区间。仅用 shown=1 统计时长和吞吐，耗时从首行 start_us 到末行 end_us。",
                "像素量按日志内部尺寸估算。CSV 无逐像素覆盖、活跃追踪行或射线数，去重帧率不代表逻辑频率或追踪帧率。",
                "追踪块来自全程日志，按最后一次脚本输入的日志位置分组。每块含 240 个成功时间戳样本，可能跨越输入或切镜，不能逐帧对齐 CSV。"
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id", help="run ID or runs/<id>")
    parser.add_argument("spans", nargs="+", help="inclusive game_frame ranges such as 3600-4200")
    parser.add_argument("--blocks", action="store_true", help="include every complete timer block")
    args = parser.parse_args()
    folder = Path(args.id)
    if folder.parent == Path("."):
        folder = run.RUNS / folder.name
    require(folder.resolve().parent == run.RUNS.resolve(), "仅支持本项目 runs/<id>")
    print(json.dumps(analyze(folder, args.spans, args.blocks), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, IndexError) as error:
        sys.exit(str(error))
