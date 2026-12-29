"""P1 supplemental paired timing. Separate from transport acceptance and game performance."""

import argparse
import json
import math
import re
import statistics
import sys
from pathlib import Path

import transport as vt


SCHEMA = "faceship.vk-overlap.v1"
EXE = vt.ROOT / "build/p1-overlap/release/vk-transfer.exe"
ASYNC_EXE = vt.ROOT / "build/p1-async/release/vk-transfer.exe"
THREADS = 1 << 20


def matrix(options):
    levels = options["overlap"]
    vt.require(isinstance(levels, list) and levels and len(set(levels)) == len(levels)
               and all(type(n) is int and 1 <= n <= 32768 for n in levels), "invalid overlap intensity")
    fixed = dict(sizes=["4k"], directions=["forward"], modes=["import"], segments=[4],
                 passes=["verify", "timing"], delay_ms=0)
    base = vt.matrix({**fixed, **{k: options[k] for k in ("rates", "frames", "warmup", "timeout")}})
    vt.require(options["frames"] <= 100000 and options["warmup"] <= 100000, "frame limit exceeded")
    split = options.get("async_compute", False)
    vt.require(type(split) is bool, "invalid async_compute")
    extra = {"async_compute": True} if split else {}
    return {f"r{case['rate']}-n{n}-{'verify' if case['verify'] else 'timing'}": {**case, "overlap": n, **extra}
            for n in levels for case in base.values()}


def cli(case):
    params = case.copy()
    split = params.pop("async_compute", False)
    return vt.cli(params) + (["--async-compute"] if split else [])


def distribution(values):
    seq = sorted(values)
    return dict(mean=statistics.fmean(seq), p50=seq[(50*len(seq)-1)//100],
                p95=seq[(95*len(seq)-1)//100], p99=seq[(99*len(seq)-1)//100])


def validate(raw, case, devices):
    base = vt.validate(raw, case, devices)
    split = case.get("async_compute", False)
    vt.expect(raw, overlap=case["overlap"], compute_threads=THREADS, transfer_queue=0, compute_queue=0 if split else 1)
    family = raw.get("queue_family")
    vt.require(type(family) is int and 0 <= family < 2**32-1, "invalid queue family")
    if split:
        compute = raw.get("compute_family")
        vt.require(type(compute) is int and 0 <= compute < 2**32-1 and compute != family,
                   "expected a separate compute queue family")
    else:
        # Older measurements omit both keys. A separate family must never be treated as legacy.
        if "async_compute" in raw:
            vt.expect(raw, async_compute=False)
        if "compute_family" in raw:
            vt.expect(raw, compute_family=family)
    records = raw["results"]
    for frame in records:
        vt.expect(frame, concurrent_first=frame["serial"] % 2 == 1)
        for key in ("compute_us", "combined_us", "concurrent_transfer_us"):
            t = frame.get(key)
            vt.require(type(t) in (float, int) and math.isfinite(t) and t > 0,
                       f"frame {frame['frame']}: invalid {key}")
        vt.require(frame["concurrent_transfer_us"] <= frame["combined_us"] + 1e-6,
                   f"frame {frame['frame']}: impossible concurrent transfer time")
    result = dict(rate=case["rate"], overlap=case["overlap"], frames=case["frames"], bytes=base["bytes"],
                  queue_family=family, verify=case["verify"])
    if split:
        result.update(async_compute=True, compute_family=compute)
    if case["verify"]:
        return result
    for source, dest in [("total_us", "transfer_us"), ("compute_us", "compute_us"),
                         ("combined_us", "combined_us"), ("concurrent_transfer_us", "concurrent_transfer_us")]:
        result[dest] = distribution(frame[source] for frame in records)
    # Each frame provides a separate baseline and a simultaneous measurement.
    result["serial_sum_us"] = distribution(f["total_us"] + f["compute_us"] for f in records)
    result["saved_us"] = distribution(f["total_us"] + f["compute_us"] - f["combined_us"] for f in records)
    result["added_to_compute_us"] = distribution(f["combined_us"] - f["compute_us"] for f in records)
    result["serial_over_combined"] = result["serial_sum_us"]["mean"] / result["combined_us"]["mean"]
    return result


def markdown(report):
    layout = ("下表仅计入同强度、同队列配置且已通过内容校验的纯计时任务。"
              "传输与计算使用目标卡不同队列族，各自使用索引 0。"
              if report.get("async_compute") else "下表仅计入同强度、同队列族且已通过内容校验的纯计时任务。")
    lines = ["# P1 合成计算与传输并发", "",
             f"校验与计时任务通过 {report['passed']} / {report['expected']}。{layout}", "",
             "正向 4K，主机内存导入，4 段。每次计算使用 1,048,576 个线程，N 为每线程循环数。"
             "时间单位为毫秒。独立耗时之和由两次测量相加，节省量为该和减并发耗时。"
             "增量为并发耗时减独立计算耗时。保留负值。结果仅用于估计这一合成负载的重叠效果。", "",
             "| rate | N | 帧数 | 独立计算均值 | 独立传输均值 | 独立耗时之和均值 | 并发均值 | 并发 P95 | 平均节省 | 平均增量 |",
             "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, row in report["results"].items():
        if row["verify"]:
            continue
        fields = ("compute_us", "transfer_us", "serial_sum_us", "combined_us", "combined_us", "saved_us",
                  "added_to_compute_us")
        cells = [f"{row[key]['p95' if i == 4 else 'mean'] / 1000:.3f}" for i, key in enumerate(fields)]
        lines.append(f"| {row['rate']} | {row['overlap']} | {row['frames']} | " + " | ".join(cells) + " |")
    if report["errors"]:
        lines += ["", "## 未通过", ""] + [f"- {name} — {error}" for name, error in report["errors"].items()]
    return "\n".join(lines) + "\n"


def evaluate(folder, execute=False):
    plan = vt.load_json(folder / "plan.json")
    vt.expect(plan, schema=SCHEMA)
    options = plan["options"]
    jobs = matrix(options)
    exe = Path(plan["executable"])
    results, errors, devices = {}, {}, {}

    def obtain(name, args):
        if execute:
            vt.require(vt.digest(exe) == plan["exe_sha256"], "executable changed during run")
            vt.invoke(folder, name, exe, args, options["timeout"])
        return vt.read_result(folder, name, args)

    name = "devices"
    try:
        devices = vt.inventory(obtain(name, ["--list"]), host_import=True)
        for index, (name, case) in enumerate(jobs.items(), 1):
            if execute:
                print(f"[{index}/{len(jobs)}] {name}", flush=True)
            row = validate(obtain(name, cli(case)), case, devices)
            if not case["verify"]:
                verified = results[name.removesuffix("-timing") + "-verify"]
                vt.expect(row, queue_family=verified["queue_family"])
                if case.get("async_compute"):
                    vt.expect(row, compute_family=verified["compute_family"])
            results[name] = row
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        errors[name] = str(exc)
    report = dict(complete=not errors and len(results) == len(jobs), expected=len(jobs), passed=len(results),
                  devices=devices, errors=errors, results=results)
    if options.get("async_compute"):
        report["async_compute"] = True
    summary = markdown(report)
    if execute:
        vt.write_json(folder / "report.json", report)
        (folder / "summary.md").write_text(summary, encoding="utf-8")
    else:
        saved = vt.load_json(folder / "report.json")
        vt.require(json.dumps(saved, sort_keys=True) == json.dumps(report, sort_keys=True),
                   f"report differs from replayed checks, errors={errors}")
        vt.require(summary == (folder / "summary.md").read_text(encoding="utf-8"), "summary mismatch")
    for name, message in errors.items():
        print(f"{name}: {message}", file=sys.stderr)
    print(f"{folder.name}: {len(results)}/{len(jobs)} accepted")
    return 0 if report["complete"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("check").add_argument("run_id")
    run = sub.add_parser("run")
    run.add_argument("run_id")
    run.add_argument("--exe", type=Path)
    for cmd in (run, sub.add_parser("plan")):
        cmd.add_argument("--overlap", nargs="+", type=int, required=True)
        cmd.add_argument("--async-compute", action="store_true", help="use a separate compute queue family")
        cmd.add_argument("--rates", nargs="+", type=int, choices=[1, 2], default=[1, 2])
        cmd.add_argument("--frames", type=int, default=60)
        cmd.add_argument("--warmup", type=int, default=10)
        cmd.add_argument("--timeout", type=int, default=300)
    args = parser.parse_args(argv)
    if args.action != "plan":
        vt.require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", args.run_id), "invalid run ID")
        folder = vt.RUNS / args.run_id
    if args.action == "check":
        return evaluate(folder)
    options = {k: getattr(args, k) for k in ("overlap", "rates", "frames", "warmup", "timeout")}
    if args.async_compute:
        options["async_compute"] = True
    jobs = matrix(options)
    if args.action == "plan":
        for name, case in jobs.items():
            print(name, *cli(case))
        return 0
    exe = (args.exe or (ASYNC_EXE if args.async_compute else EXE)).resolve(strict=True)
    plan = dict(schema=SCHEMA, executable=str(exe), exe_sha256=vt.digest(exe), options=options)
    folder.mkdir(parents=True, exist_ok=False)
    vt.write_json(folder / "plan.json", plan)
    return evaluate(folder, execute=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError) as error:
        sys.exit(str(error))
