"""Recompute the exact expected P6.2 branches from the untouched reference hits."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "build/p2/python"))
import numpy as np


def expected(met, made, lo, hi):
    """Use stripes to bound temporary memory even for large or mostly solid scenes."""
    h, w = met.shape
    if not (0 <= lo < hi <= h):
        raise ValueError("invalid delegated rows")
    hits = remote = kept = sparse = probes = materials = 0
    for y0 in range(0, h, 96):
        part = met[y0:y0 + 96]
        y, x = np.nonzero(part != 0xffffffff)
        if np.any(part[y, x] >= len(made)):
            raise ValueError("invalid reference record")
        hit_material = made[part[y, x]]
        y += y0
        inside = (lo <= y) & (y < hi)
        probe = ((x & 7) == 3) & ((y & 7) == 3)
        hits += len(y)
        remote += int(inside.sum())
        probes += int((inside & probe).sum())
        materials += int((inside & hit_material).sum())
        kept += int((inside & (probe | hit_material)).sum())
        sparse += int((~inside & probe).sum())
    return dict(hits=hits, remote_hits=remote, probe_hits=probes, material_hits=materials,
                primary=dict(skipped=remote-kept, evaluated=hits-remote+kept,
                             retained=kept, written=w*(h-hi+lo)),
                worker=dict(skipped=0, evaluated=remote+sparse, retained=sparse, written=w*(hi-lo)))


def verify(folder):
    jobs, counters = {}, {}
    with (folder / "game.log").open(encoding="utf-8", errors="replace") as log:
        for line in log:
            if not line.startswith(("[p62-work] worker=1 ", "[p62-count] ")):
                continue
            row = {k:int(v) for k,v in (token.split("=",1) for token in line.split()[1:])}
            pair = row["trace_frame"], row["worker"]
            table = jobs if line.startswith("[p62-work]") else counters
            if pair in table:
                raise ValueError(f"duplicate {pair}")
            table[pair] = row
    result = []
    for path in sorted((folder / "p2").glob("primary-*.json")):
        info = json.loads(path.read_text(encoding="utf-8"))
        t, w, h, n = (info[k] for k in ("trace_frame","width","rows","records"))
        if info["record_bytes"] != 172 or info["rate"] != 1:
            raise ValueError("expected native 1:1 hits and P5 172-byte records")
        job = jobs[t, 1]
        met = np.memmap(path.with_suffix(".met.bin"), dtype="<u4", mode="r", shape=(h,w,5))[:,:,0]
        records = np.memmap(path.with_suffix(".records.bin"), dtype="<u4", mode="r", shape=(n,43))
        # Record.material[1] tells material_at whether the draw has a surface definition.
        summary = expected(met, (records[:,41] & 0x1000000) != 0, job["lo"], job["hi"])
        for worker, role in enumerate(("primary","worker")):
            actual = counters.pop((t,worker))
            if actual["game_frame"] != info["game_frame"] or any(
                    actual[k] != v for k,v in summary[role].items()):
                raise ValueError(f"trace {t} role {role} GPU branch counts differ")
        result.append(dict(game_frame=info["game_frame"],trace_frame=t,**summary))
    if not result or counters:
        raise ValueError("missing reference or unmatched GPU counters")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(verify(parser.parse_args().folder), indent=2))
