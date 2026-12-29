"""Offline per-pass audit. Example: pass_window.py p0-diag-sky-01 3800-4600"""

import argparse
import csv
import json
import math
import re
import statistics
import sys
from collections import Counter
from pathlib import Path

import run
import window
from window import require

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "validation"))
import transport


PASSES = tuple(run.PASSES[:-1])  # denoise in game.log is already temporal through finish.
TICKS = [f"tick{i}" for i in range(len(PASSES)+1)]
META = "row game_frame shown slot trace_frame width rows rate paths phase bounces".split()
HEADER = [*META, "period_ns", "bits", *TICKS, *(f"{name}_us" for name in PASSES)]


def duration_us(raw, period, bits):
    ticks = [int(raw[k]) for k in TICKS]
    mask = (1 << bits) - 1
    require(all(0 <= t <= mask for t in ticks), "tick 超出有效位数")
    values = {}
    for name, a, b in zip(PASSES, ticks, ticks[1:]):
        dt = ((b - a) & mask) * period / 1000
        given = float(raw[name + "_us"])
        require(math.isfinite(given) and given >= 0 and abs(given-dt) <= 0.00000051,
                f"{name} 与时间戳差不符")
        values[name] = dt
    require(0 < sum(values.values()) < (mask+1)*period/1000, "追踪总耗时无效")
    return values, ticks[-1] * period / 1000


def read_audit(path, frames, width, rate, paths, bounces):
    previous, clock = -1, None
    in_flight = {2, 3}  # renderer.rs::FEWER_IN_FLIGHT or FRAMES_IN_FLIGHT for the entire run.
    # renderer.rs::efb_extent maps 456 picture lines into a 528-line framebuffer.
    max_rows = math.ceil((width * 9 // 16) * 528 / 456)
    audit = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        require(reader.fieldnames == HEADER, "frames.trace.csv 列不匹配")
        for n, raw in enumerate(reader, 1):
            try:
                require(None not in raw and None not in raw.values(), "列数不符")
                meta = {k: int(raw[k]) for k in META}
                row = meta["row"]
                require(previous < row < len(frames), "绘制行越界、重复或倒序")
                previous = row
                frame = frames[row]
                require((meta["game_frame"], meta["shown"]) == (int(frame["game_frame"]), int(frame["shown"])),
                        "game_frame 或 shown 不匹配")
                in_flight = {count for count in in_flight if row % count == meta["slot"]}
                require(in_flight and meta["trace_frame"] == n, "slot 或 trace_frame 不连续")
                require(meta["width"] == width and 0 < meta["rows"] <= max_rows, "追踪宽度或有效行数越界")
                phase = (0, 3, 1, 2)[n % 4] if rate == 2 else 0
                require((meta["rate"], meta["paths"], meta["bounces"], meta["phase"]) ==
                        (rate, paths, bounces, phase), "rate、paths、bounces 或 phase 不匹配")
                period, bits = float(raw["period_ns"]), int(raw["bits"])
                require(math.isfinite(period) and period > 0 and 32 <= bits <= 64, "无效的 Vulkan 时钟")
                if clock is None:
                    clock = (period, bits)
                require(clock == (period, bits), "同一运行的时钟变化")
                stages, end = duration_us(raw, period, bits)
                gpu = None if frame["gpu_us"] == "" else int(frame["gpu_us"])
                if gpu is not None:
                    # Original gpu_us is truncated to integer microseconds. Its end clock
                    # includes swapchain waiting, the reported work duration excludes it.
                    wait = int(frame["image_wait_us"])
                    tail = math.remainder(int(frame["gpu_end_us"]) - end, (1 << bits)*period/1000)
                    require(gpu > 0 and wait >= 0 and sum(stages.values()) <= gpu+1
                            and -2 <= tail and tail + sum(stages.values()) <= gpu+wait+3,
                            "追踪时间戳与对应绘制行的 GPU 时间区间不符")
                audit.append({**meta, "gpu_us": gpu, "stages": stages})
            except (ValueError, KeyError, TypeError, OverflowError) as exc:
                raise ValueError(f"frames.trace.csv 第 {n+1} 行，{exc}") from exc
    require(audit, "缺少逐帧追踪记录")
    return audit, clock


def transfer_reference(folder, rate):
    """Recheck the matching verified and uninstrumented trials, including their raw data."""
    plan = transport.load_json(folder / "plan.json")
    transport.expect(plan, schema=transport.SCHEMA)
    jobs = transport.matrix(plan["options"])
    report = transport.load_json(folder / "report.json")
    transport.expect(report, complete=True)
    devices = transport.inventory(transport.read_result(folder, "devices", ["--list"]), host_import=True)
    for step in ("verify", "timing"):
        name = f"4k-r{rate}-forward-import-s4-{step}"
        job = jobs[name]
        require(job["frames"] >= 1000 and not job["delay_ms"], "P1 样本不足或有延迟注入")
        raw = transport.read_result(folder, name, transport.cli(job))
        checked = transport.validate(raw, job, devices)
        require(checked == report["results"][name], f"P1 报告与 {name} 不符")
    return {"id": folder.name, "case": name, "bytes": checked["bytes"],
            "mean_us": checked["mean_us"], "p95_us": checked["total_p95_us"]}


def summarize(audit, span, shown, transfer):
    lo, hi = map(int, span.split("-"))
    traced = [r for r in audit if lo <= r["game_frame"] <= hi]
    visible = [r for r in traced if r["shown"]]
    pairs = [r for r in visible if r["gpu_us"] is not None]
    require(pairs, f"{span} 无匹配的已呈现 PT 与 GPU 数据")
    times = [r["gpu_us"] for r in pairs]
    gpu = statistics.fmean(times)
    stages = {name: statistics.fmean(r["stages"][name] for r in pairs) for name in PASSES}
    bounce = stages["bounce"]
    require(0 < bounce < gpu, "bounce 无有效关键路径预算")
    reduced = gpu - bounce / 2
    rate = pairs[0]["rate"]
    w = (pairs[0]["width"] + rate - 1) // rate
    sizes = Counter(r["rows"] for r in pairs)
    payloads = {16 * w * ((rows + 2*rate - 1) // (2*rate)) for rows in sizes}
    result = dict(requested=[lo, hi], shown=shown, trace_rows=len(traced), shown_traces=len(visible),
                  paired=len(pairs), missing_gpu=len(visible)-len(pairs), paired_fraction_of_shown=len(pairs)/shown,
                  distinct_game_frames=len({r["game_frame"] for r in pairs}),
                  trace_frame_range=[pairs[0]["trace_frame"], pairs[-1]["trace_frame"]],
                  rows_histogram=dict(sizes), half_payload_bytes=sorted(payloads),
                  gpu_mean_ms=gpu/1000, gpu_median_ms=statistics.median(times)/1000,
                  stage_mean_ms={k: v/1000 for k, v in stages.items()}, bounce_mean_ms=bounce/1000,
                  bounce_share=bounce/gpu, ideal_speedup=gpu/reduced,
                  budget_for_1_2x_ms=(gpu/1.2-reduced)/1000)
    if transfer:
        result["payload_matches_p1"] = payloads == {transfer["bytes"]}
        result["serial_transfer_estimate"] = {
            key: {"predicted_ms": (reduced + transfer[key])/1000,
                  "speedup": gpu / (reduced + transfer[key])} for key in ("mean_us", "p95_us")}
    return result


def analyze(folder, spans, reference):
    # Reuse the stock report checks, but never infer trace attribution from timer blocks.
    base = window.analyze(folder, spans)
    plan = transport.load_json(folder / "plan.json")
    rate, paths = (int(plan["env"][key]) for key in ("SB4_PT_RATE", "SB4_PT_PATHS"))
    matches = re.findall(r"^path_tracing_bounces = (\d+)$", plan["settings"], re.M)
    require(len(matches) == 1 and rate in (1, 2) and 1 <= paths <= 4 and 1 <= int(matches[0]) <= 4,
            "采样预算无效")
    bounces = int(matches[0])
    width = base["renderer"]["width"]
    with (folder / "frames.csv").open(encoding="utf-8-sig", newline="") as stream:
        frames = list(csv.DictReader(stream))
    audit, clock = read_audit(folder / "frames.trace.csv", frames, width, rate, paths, bounces)
    require(len(audit) >= 240*base["trace_whole_run"]["complete_blocks"], "诊断样本少于已输出计时块")
    transfer = transfer_reference(reference, rate) if reference and width == 3840 else None
    return {"id": folder.name, "exe_sha256": plan["exe_sha256"], "width": width, "rate": rate,
            "paths": paths, "bounces": bounces, "period_ns": clock[0], "bits": clock[1],
            "trace_rows_checked": len(audit), "p1_reference": transfer,
            "windows": [summarize(audit, span, ws["shown"], transfer)
                        for span, ws in zip(spans, base["windows"])],
            "notes": [
                "仅统计诊断版逐行对应且 shown=1、有 GPU 时间的实际追踪绘制。分母为这些绘制的 GPU 时间之和，不是显示 FPS。",
                "理想上限只将 bounce 均分。粗估将 P1 正向四段回传均值或 P95 全额相加，不计重叠、镜像和额外提交。不是双卡实测。",
                "payload_matches_p1 为 false 时，P1 数字仅为固定全画幅参考，未按实际行数缩放。"
            ]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id")
    parser.add_argument("spans", nargs="+")
    parser.add_argument("--transport", default="p1-segments-002", help="P1 run ID or none")
    args = parser.parse_args()
    require(all(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}", s) for s in (args.id, args.transport)),
            "运行编号不合法")
    ref = None if args.transport == "none" else run.RUNS / args.transport
    print(json.dumps(analyze(run.RUNS / args.id, args.spans, ref), ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError) as error:
        sys.exit(str(error))
