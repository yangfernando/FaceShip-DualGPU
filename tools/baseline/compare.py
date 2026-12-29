"""Pair FaceShip frame-N.png captures by frame number. Windows, Python 3.10+."""
import argparse
import collections
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import sys
import zlib

HERE = Path(__file__).resolve().parent
DECODER = """
$ErrorActionPreference = 'Stop'
Add-Type -ReferencedAssemblies System.Drawing -Path ./PngMetrics.cs
$pairs = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
foreach ($p in $pairs) {
    [PngMetrics]::Compare($p.left,$p.right,$p.width,$p.height) | ConvertTo-Json -Compress
}
"""


def metrics(jobs):
    if not jobs:
        return []
    proc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", DECODER],
                          cwd=HERE, input=json.dumps(jobs).encode("ascii"), capture_output=True,
                          timeout=300)
    if proc.returncode:
        raise ValueError(f"PNG decode failed: {proc.stderr.decode(errors='replace')}")
    rows = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    if len(rows) != len(jobs):
        raise ValueError("Incomplete PNG metrics")
    return rows


def describe(path):
    raw = path.read_bytes()
    if (len(raw) < 45 or raw[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            or zlib.crc32(raw[12:29]) != int.from_bytes(raw[29:33], "big")
            or not raw.endswith(b"\0\0\0\0IEND\xaeB\x60\x82")):
        raise ValueError(f"Invalid or truncated PNG: {path}")
    w, h, depth, kind = struct.unpack_from(">IIBB", raw, 16)
    if depth != 8 or kind not in (2, 6) or not (1 <= w <= 16384 and 1 <= h <= 16384):
        raise ValueError(f"Expected SDR RGB8/RGBA8 PNG: {path}")
    return {"name": path.name, "size": [w, h], "sha256": hashlib.sha256(raw).hexdigest()}


def schedule(root):
    plan = root / "plan.json"
    if not plan.is_file():
        return None
    command = json.loads(plan.read_text(encoding="utf-8-sig"))["command"]
    keys = ("--dump-from", "--dump-to", "--dump-every")
    if not all(key in command for key in keys):
        return None
    start, end, step = (int(command[command.index(key) + 1]) for key in keys)
    if step <= 0 or start < 0 or end < start or (end - start) // step > 100000:
        raise ValueError("Invalid or oversized dump schedule")
    # renderer.rs uses picture % every, not (picture - from) % every.
    return set(range(start + (-start % step), end + 1, step))


def collect(directory, start, end):
    path = directory.resolve()
    if (path / "images").is_dir():
        path = path / "images"
    files = {}
    for image in path.iterdir():
        m = re.fullmatch(r"frame-(\d+)\.png", image.name, re.I)
        if not m or not start <= int(m[1]) <= end:
            continue
        number = int(m[1])
        if number in files:
            raise ValueError(f"Ambiguous frame {number} in {path}")
        files[number] = describe(image)
    expected = schedule(path.parent if path.name == "images" else path)
    sizes = collections.Counter(f"{p['size'][0]}x{p['size'][1]}" for p in files.values())
    return path, files, {
        "directory": str(path), "count": len(files), "resolutions": sizes,
        "missing_from_plan": None if expected is None else sorted(
            n for n in expected - files.keys() if start <= n <= end)}


def compare(left, right, start=0, end=sys.maxsize):
    if not 0 <= start <= end:
        raise ValueError("Invalid frame range")
    a, left_files, linfo = collect(left, start, end)
    b, right_files, rinfo = collect(right, start, end)
    if a.samefile(b):
        raise ValueError("Two distinct capture directories are required")
    numbers = sorted(left_files.keys() | right_files.keys())
    jobs, pairs, frames, mismatches = [], [], [], []
    for number in numbers:
        l, r = left_files.get(number), right_files.get(number)
        frame = {"frame": number, "left": l, "right": r}
        frames.append(frame)
        if not l or not r:
            continue
        if l["size"] != r["size"]:
            mismatches.append(number)
            continue
        width, height = l["size"]
        frame["equal_file"] = l["sha256"] == r["sha256"]
        pairs.append(frame)
        jobs.append({"left": str(a / l["name"]), "right": str(b / r["name"]),
                     "width": width, "height": height})
    for frame, values in zip(pairs, metrics(jobs), strict=True):
        frame.update(values)
    complete = (bool(pairs) and len(pairs) == len(numbers)
                and not linfo["missing_from_plan"] and not rinfo["missing_from_plan"])
    return {
        "left": linfo, "right": rinfo, "paired": len(pairs),
        "missing_left": sorted(right_files.keys() - left_files.keys()),
        "missing_right": sorted(left_files.keys() - right_files.keys()),
        "resolution_mismatch": mismatches, "complete": complete,
        "equal_rgba_frames": sum(p["equal_rgba"] for p in pairs),
        "equal_file_frames": sum(p["equal_file"] for p in pairs),
        "all_pixels_equal": complete and all(p["equal_rgba"] for p in pairs),
        "changed_pixels": sum(p["changed_pixels"] for p in pairs),
        "min_ssim": min((p["ssim"] for p in pairs), default=None),
        "max_mae_rgb8": max((p["mae_rgb8"] for p in pairs), default=None),
        "scene_confirmed": False, "frames": frames}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("left", type=Path)
    parser.add_argument("right", type=Path)
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--end", type=int, default=sys.maxsize)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--require-equal", action="store_true")
    args = parser.parse_args()
    result = compare(args.left, args.right, args.start, args.end)
    if args.output:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        with args.output.open("x", encoding="utf-8") as file:
            json.dump(result, file, indent=2, ensure_ascii=False, allow_nan=False)
        result.pop("frames")
    print(json.dumps(result, indent=2, allow_nan=False))
    return int(not result["complete"] or (args.require_equal and not result["all_pixels_equal"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f"FAIL: {error}")
