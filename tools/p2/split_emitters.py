"""Reconstruct emitter membership from P2 capture buffers, separately from image equality."""
import argparse
import json
import math
from pathlib import Path
import struct
import sys


def audit(records, emits, gathered, ordered):
    # Locked Record is 23 words of Blocks followed by 20 words for geometry/material.
    n, tail = divmod(len(records), 172)
    if not n or tail or len(emits) != n * 32 or len(gathered) != n * 36 + 4:
        raise ValueError("Invalid record/emit/gathered buffer lengths")
    expected, weighted = [], 0
    for r in range(n):
        corners = struct.unpack_from("<I", records, 172 * r + 112)[0]
        flags = struct.unpack_from("<I", records, 172 * r + 156)[0]
        values = struct.unpack_from("<8f", emits, 32 * r)
        sums = struct.unpack_from("<7f", gathered, 32 * r)
        if not all(map(math.isfinite, values + sums)) or min(sums) < 0:
            raise ValueError(f"{r}: invalid accumulated material")
        # Non-solid records may contain glow_mark(), not an emitter weight.
        if flags & 1024:
            if not 0 <= values[0] <= 1:
                raise ValueError(f"{r}: invalid solid emission")
            area = sums[6]
            weighted += area > 0
            for channel in range(3):
                whole = sums[channel] / area if area else 0
                own = sums[channel + 3] / area if area else 0
                if max(abs(whole - values[channel + 1]),
                       abs(whole - own - values[channel + 4])) > 2e-6:
                    raise ValueError(f"{r}: emitted color differs from weighted sample totals")
            if values[0] > 0 and corners >= 3:
                expected.append(r)
    count = struct.unpack_from("<I", gathered, n * 32)[0]
    if count != len(expected):
        raise ValueError("Emitter count differs from the eligible records")
    ids = list(struct.unpack_from(f"<{count}I", gathered, n * 32 + 4))
    if sorted(ids) != expected or (ordered and ids != expected):
        raise ValueError("Emitter membership or stable record order mismatch")
    return {"weighted_records": weighted, "emitters": count, "ascending": ids == expected}


def review(folder):
    plan = json.loads((folder / "plan.json").read_text(encoding="utf-8-sig"))
    stable = plan["build"]["stable_emitters"]
    samples = {}
    for path in sorted((folder / "p2").glob("*.json")):
        meta = json.loads(path.read_text(encoding="utf-8"))
        if meta["schema"] != "faceship.p2.v1" or meta["record_bytes"] != 172:
            raise ValueError("Unexpected capture format")
        blobs = [path.with_suffix(f".{kind}.bin").read_bytes()
                 for kind in ("records", "emits", "gathered")]
        if len(blobs[0]) != meta["records"] * 172:
            raise ValueError(f"{path.name}: invalid record count")
        samples[path.stem] = audit(*blobs, stable)
    if not samples:
        raise ValueError("No GPU captures")
    return {"stable": stable, "samples": samples,
            "captures_with_multiple_emitters": sum(s["emitters"] > 1 for s in samples.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    try:
        print(json.dumps(review(parser.parse_args().folder), indent=2))
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"FAIL: {error}")
