"""Serial P1 matrix runner and offline verifier. Python 3.10+, standard library."""

import argparse
import csv
import hashlib
import io
import itertools
import json
import math
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
RUNS = ROOT / "runs"
EXE = ROOT / "tools/vk-transfer/target/release/vk-transfer.exe"
SIZES = {"720p": (1280, 720), "1080p": (1920, 1080), "odd": (1281, 721), "4k": (3840, 2160)}
DIRECTIONS = {"forward": ("03:00.0", "01:00.0"), "reverse": ("01:00.0", "03:00.0")}
DIMENSIONS = {
    "sizes": tuple(SIZES),
    "rates": (1, 2),
    "directions": tuple(DIRECTIONS),
    "modes": ("copy", "import"),
    "segments": (1, 2, 4),
    "passes": ("verify", "timing"),
}
DEFAULTS = {**DIMENSIONS, "modes": ("copy",), "segments": (1,)}
STAGES = ("out_us", "cpu_us", "in_us", "total_us")
SCHEMA = "faceship.vk-transfer.v1"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def expect(data, **fields):
    require(isinstance(data, dict), "expected a JSON object")
    for key, wanted in fields.items():
        require(key in data, f"missing {key}")
        got = data[key]
        require(type(got) is type(wanted) and got == wanted, f"{key}: expected {wanted!r}, got {got!r}")


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def load_json(path):
    def unique_fields(pairs):
        obj = dict(pairs)
        require(len(obj) == len(pairs), f"duplicate JSON key in {path.name}")
        return obj

    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique_fields)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(data, host_import=False):
    require(isinstance(data, dict) and isinstance(data.get("devices"), list), "missing devices")
    by_pci = {}
    seen_uuids = set()
    seen_aliases = set()
    seen_luids = set()
    for row in data["devices"]:
        require(isinstance(row, dict), "invalid device")
        addr, uuid = row.get("pci"), row.get("uuid")
        require(isinstance(addr, str) and addr not in by_pci, f"duplicate/invalid PCI address {addr}")
        require(isinstance(uuid, str) and re.fullmatch("[0-9a-fA-F]{32}", uuid)
                and int(uuid, 16) != 0 and uuid.lower() not in seen_uuids, f"duplicate/invalid UUID {uuid}")
        luid = row.get("luid")
        if luid != "":
            require(isinstance(luid, str) and re.fullmatch("[0-9a-fA-F]{16}", luid)
                    and luid.lower() not in seen_luids, f"duplicate/invalid LUID {luid}")
            seen_luids.add(luid.lower())
        if addr in DIRECTIONS["forward"] and host_import:
            expect(row, host_import=True)
            align = row.get("host_alignment")
            require(type(align) is int and align > 0 and align & (align - 1) == 0,
                    f"invalid import alignment for {addr}")
        aliases = row.get("aliases")
        require(isinstance(aliases, list) and aliases, f"missing aliases for {addr}")
        for alias in aliases:
            require(type(alias) is int and alias >= 0 and alias not in seen_aliases, f"invalid alias {alias}")
            seen_aliases.add(alias)
        seen_uuids.add(uuid.lower())
        by_pci[addr] = uuid
    require(set(DIRECTIONS["forward"]).issubset(by_pci), "missing one or both physical GPUs")
    return by_pci


def matrix(options):
    """Regenerate every expected job from the plan, never from available files."""
    for key, allowed in DIMENSIONS.items():
        values = options[key]
        require(isinstance(values, list) and values and len(set(values)) == len(values)
                and all(type(v) is type(allowed[0]) and v in allowed for v in values), f"invalid {key}")
    for key, minimum in (("frames", 1), ("warmup", 0), ("delay_ms", 0), ("timeout", 1)):
        require(type(options[key]) is int and options[key] >= minimum, f"invalid {key}")
    cases = {}
    for size, rate, direction, mode, segments, step in itertools.product(*(options[k] for k in DIMENSIONS)):
        src, dst = DIRECTIONS[direction]
        width, height = SIZES[size]
        name = f"{size}-r{rate}-{direction}-{mode}-s{segments}-{step}"
        cases[name] = dict(src=src, dst=dst, width=width, height=height, rate=rate,
                           frames=options["frames"], warmup=options["warmup"], mode=mode,
                           segments=segments, delay_ms=options["delay_ms"], verify=step == "verify")
    return cases


def cli(case):
    args = []
    for key, value in case.items():
        if key != "verify":
            args.extend(["--" + key.replace("_", "-"), str(value)])
    if case["verify"]:
        args.append("--verify")
    return args


def memory_flags(value, required):
    allowed = {"DEVICE_LOCAL", "HOST_VISIBLE", "HOST_COHERENT", "HOST_CACHED"}
    require(isinstance(value, str), "missing memory flags")
    flags = value.split(" | ")
    require(len(set(flags)) == len(flags) and required <= set(flags) <= allowed, f"invalid memory flags {value}")


def validate_ranges(data, case, width, start, rows):
    for key in ("src_images", "dst_images"):
        images = data.get(key)
        require(isinstance(images, list) and len(images) == 2, f"{key}: expected two images")
        for flags in images:
            memory_flags(flags, {"DEVICE_LOCAL"})
    counts = case["segments"]
    ranges = data.get("ranges")
    require(isinstance(ranges, list) and len(ranges) == counts, "segment count mismatch")
    required = {"HOST_VISIBLE"}
    if case["mode"] == "import":
        required.add("HOST_COHERENT")
    for index, row in enumerate(ranges):
        lower = start + rows * index // counts
        upper = start + rows * (index + 1) // counts
        plane = (upper - lower) * width * 8
        expect(row, start_row=lower, rows=upper-lower, bytes=2*plane, offsets=[0, plane])
        require(all(type(v) is int for v in row["offsets"]), f"segment {index}: non-integer offsets")
        for field in ("src_memory", "dst_memory"):
            memory_flags(row.get(field), required)


def validate(data, case, devices):
    """Reconstruct geometry independently of the executable's reported layout."""
    rate = case["rate"]
    width = (case["width"] + rate - 1) // rate
    height = (case["height"] + rate - 1) // rate
    start = height // 2
    rows = height - start
    payload = width * rows * 2 * 8
    expect(data, **case, src_uuid=devices[case["src"]], dst_uuid=devices[case["dst"]],
           slots=3, trace_width=width, trace_height=height, start_row=start, rows=rows, bytes=payload)
    validate_ranges(data, case, width, start, rows)
    records = data.get("results")
    require(isinstance(records, list) and len(records) == case["frames"], "incomplete frame sequence")
    for i, record in enumerate(records):
        serial = case["warmup"] + i
        expect(record, frame=i, serial=serial, slot=serial % 3, verified=case["verify"],
               previous_serial=serial-3 if serial >= 3 else None)
        for field in STAGES:
            value = record.get(field)
            require(type(value) in (float, int) and math.isfinite(value) and value >= 0,
                    f"frame {i}: invalid {field}")
        out, cpu, incoming, total = (record[k] for k in STAGES)
        require((cpu == 0) == (case["mode"] == "import"), f"frame {i}: CPU copy contradicts mode")
        # A single segment is fully serialized. Across segments the timers can overlap.
        minimum = out + cpu + incoming if case["segments"] == 1 else max(out, cpu, incoming)
        require(out > 0 and incoming > 0 and total > 0 and total + 1e-6 >= minimum,
                f"frame {i}: invalid elapsed time")
    result = {**case, "trace_width": width, "trace_height": height, "start_row": start,
              "rows": rows, "bytes": payload}
    for field in STAGES:
        times = sorted(record[field] for record in records)
        # Nearest rank: index ceil(q*N/100) - 1, defined even in short smoke tests.
        for q in (50, 95, 99):
            result[f"{field[:-3]}_p{q}_us"] = times[(q * len(times) - 1) // 100]
    elapsed = [record["total_us"] for record in records]
    result["mean_us"] = statistics.fmean(elapsed)
    result["max_us"] = max(elapsed)
    result["effective_GBps"] = payload / result["mean_us"] / 1000
    return result


def invoke(folder, name, executable, args, timeout):
    stdout = folder / f"{name}.json"
    stderr = folder / f"{name}.stderr.log"
    status = {"args": args, "exit_code": None, "timeout": False}
    started = time.monotonic()
    with stdout.open("xb") as out, stderr.open("xb") as err:
        try:
            proc = subprocess.run([str(executable), *args], stdout=out, stderr=err, timeout=timeout)
            status["exit_code"] = proc.returncode
        except subprocess.TimeoutExpired:
            status["timeout"] = True
        except OSError as exc:
            status["error"] = str(exc)
    status["wall_seconds"] = time.monotonic() - started
    status["stdout_sha256"] = digest(stdout)
    write_json(folder / f"{name}.status.json", status)


def read_result(folder, name, args):
    status = load_json(folder / f"{name}.status.json")
    expect(status, args=args, timeout=False, exit_code=0)
    stdout = folder / f"{name}.json"
    expect(status, stdout_sha256=digest(stdout))
    return load_json(stdout)


def evaluate(folder, execute=False, keep_going=False):
    plan = load_json(folder / "plan.json")
    expect(plan, schema=SCHEMA)
    options = plan["options"]
    cases = matrix(options)
    exe = Path(plan["executable"])
    results, errors = {}, {}

    def obtain(name, args):
        if execute:
            require(digest(exe) == plan["exe_sha256"], "executable changed during run")
            invoke(folder, name, exe, args, options["timeout"])
        return read_result(folder, name, args)

    try:
        devices = inventory(obtain("devices", ["--list"]), host_import="import" in options["modes"])
    except (OSError, ValueError, TypeError) as exc:
        errors["devices"] = str(exc)
        devices = {}
    if devices:
        for index, (name, case) in enumerate(cases.items(), 1):
            if execute:
                print(f"[{index}/{len(cases)}] {name}", flush=True)
            try:
                results[name] = validate(obtain(name, cli(case)), case, devices)
            except (OSError, ValueError, TypeError, OverflowError) as exc:
                errors[name] = str(exc)
                if execute and not keep_going:
                    break

    # A short run, delay injection, or one missing direction cannot satisfy the full matrix.
    complete = not errors and len(results) == len(cases)
    full = (complete and options["frames"] >= 1000 and not options["delay_ms"]
            and all(set(options[k]) == set(DIMENSIONS[k]) for k in ("sizes", "directions", "rates", "passes")))
    report = dict(complete=complete, full_matrix_for_selected_modes_and_segments=full,
                  expected=len(cases), passed=len(results), devices=devices, errors=errors, results=results)
    if execute:
        write_json(folder / "report.json", report)
    else:
        saved = load_json(folder / "report.json")
        require(json.dumps(report, sort_keys=True) == json.dumps(saved, sort_keys=True),
                "saved report does not match replayed checks" + (f": {next(iter(errors.items()))}" if errors else ""))
    export(folder, report, check_only=not execute)
    for name, message in errors.items():
        print(f"{name}: {message}", file=sys.stderr)
    print(f"{folder.name}: {len(results)}/{len(cases)} accepted, full matrix = {full}")
    return 0 if complete else 1


def export(folder, report, check_only=False):
    def output(name, text):
        path = folder / name
        if check_only:
            require(path.read_text(encoding="utf-8") == text.replace("\r\n", "\n"),
                    f"{name} does not match replayed checks")
        else:
            with path.open("x", encoding="utf-8", newline="") as stream:
                stream.write(text)

    results = report["results"]
    if results:
        stream = io.StringIO(newline="")
        writer = csv.DictWriter(stream, fieldnames=["case", *next(iter(results.values()))])
        writer.writeheader()
        writer.writerows({"case": name, **row} for name, row in results.items())
        output("summary.csv", stream.getvalue())
    lines = ["# P1 双卡传输记录", "",
             f"所选组合通过 {report['passed']} / {report['expected']}。"
             + ("已覆盖所选模式与分段数的完整矩阵。" if report["full_matrix_for_selected_modes_and_segments"]
                else "未达到完整矩阵验收条件。"),
             "", "下表仅列无延迟注入的计时任务。微秒按最近秩计算分位数，有效 GB/s 按两图总字节除以平均端到端时间换算。"
             "分段时出卡和入卡可能重叠。逐帧校验任务及各阶段数据见 report.json。", "",
             "| 组合 | 字节/帧 | 帧数 | P50 μs | P95 μs | P99 μs | 有效 GB/s |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for name, row in results.items():
        if not row["verify"] and not row["delay_ms"]:
            lines.append(f"| {name} | {row['bytes']} | {row['frames']} | {row['total_p50_us']:.2f} | "
                         f"{row['total_p95_us']:.2f} | {row['total_p99_us']:.2f} | {row['effective_GBps']:.3f} |")
    if report["errors"]:
        lines += ["", "## 未通过", ""] + [f"- {name} — {error}" for name, error in report["errors"].items()]
    output("summary.md", "\n".join(lines) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("check", help="re-evaluate saved output without launching the benchmark").add_argument("run_id")
    run = sub.add_parser("run", help="execute a serial matrix in a new runs/<run_id> directory")
    run.add_argument("run_id")
    run.add_argument("--exe", type=Path, default=EXE)
    run.add_argument("--keep-going", action="store_true", help="continue other cases after a failed case")
    for cmd in (run, sub.add_parser("plan", help="print jobs without running or writing anything")):
        for key, allowed in DIMENSIONS.items():
            cmd.add_argument("--" + key, type=type(allowed[0]), choices=allowed, nargs="+", default=list(DEFAULTS[key]))
        cmd.add_argument("--frames", type=int, default=1000)
        cmd.add_argument("--warmup", type=int, default=10)
        cmd.add_argument("--delay-ms", type=int, default=0)
        cmd.add_argument("--timeout", type=int, default=300, help="seconds per subprocess")
    args = parser.parse_args(argv)
    if args.action != "plan":
        require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,79}", args.run_id), "invalid run ID")
        folder = RUNS / args.run_id
    if args.action == "check":
        return evaluate(folder)
    options = {k: getattr(args, k) for k in (*DIMENSIONS, "frames", "warmup", "delay_ms", "timeout")}
    cases = matrix(options)
    if args.action == "plan":
        for name, case in cases.items():
            print(name, *cli(case))
        return 0
    exe = args.exe.resolve(strict=True)
    plan = dict(schema=SCHEMA, executable=str(exe), exe_sha256=digest(exe), options=options)
    folder.mkdir(parents=True, exist_ok=False)
    write_json(folder / "plan.json", plan)
    return evaluate(folder, execute=True, keep_going=args.keep_going)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, KeyError) as error:
        sys.exit(str(error))
