"""Windows GPU identity audit. Use --probe or -- followed by run.py arguments."""
import argparse
import csv
import ctypes as C
from ctypes import wintypes as W
from collections import defaultdict
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import run


DEFAULT_INVENTORY = run.RUNS / "p0-inventory-001" / "dxgi.csv"
COUNTER = r"\GPU Engine(*)\Utilization Percentage"
INSTANCE = re.compile(
    r"pid_(\d+)_luid_0x([0-9a-f]{1,8})_0x([0-9a-f]{1,8})_phys_(\d+)_eng_(\d+)_engtype_(.+)", re.I)
COLUMNS = ("sample", "seconds", "pid", "luid", "pci", "phys", "engine", "type", "percent")


def inventory(path):
    cards = {}
    with path.open("rb") as stream:
        encoding = "utf-16" if stream.read(2) in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    with path.open(encoding=encoding, newline="") as stream:
        for row in csv.DictReader(stream):
            luid = row["luid"].upper()
            pci = row["render_pci"].lower()
            if not (re.fullmatch(r"[A-F0-9]{8}-[A-F0-9]{8}", luid)
                    and re.fullmatch(r"(?:[a-f0-9]{4}:)?[a-f0-9]{2}:[a-f0-9]{2}\.[0-7]", pci)):
                raise ValueError(f"Invalid DXGI identity: {luid} / {pci}")
            if luid in cards and cards[luid]["pci"] != pci:
                raise ValueError("Ambiguous DXGI LUID")
            cards[luid] = {"pci": pci, "name": row["name"], "outputs": int(row["outputs"])}
    if not cards:
        raise ValueError("Empty DXGI inventory")
    return cards


def identify(name, pid, cards, percent):
    match = INSTANCE.fullmatch(name)
    if not match or int(match[1]) != pid or not math.isfinite(percent) or percent < 0:
        return None
    luid = f"{int(match[2],16):08X}-{int(match[3],16):08X}"
    return {"pid": pid, "luid": luid, "pci": cards.get(luid, {}).get("pci"),
            "phys": int(match[4]), "engine": int(match[5]), "type": match[6].lower(),
            "percent": percent}


def summarize(rows):
    # Keep copy/display activity visible but never infer rendering from it alone.
    engines = defaultdict(list)
    activity = defaultdict(dict)
    unknown = set()
    for r in rows:
        engines[(r["pci"], r["luid"], r["type"], r["engine"])].append(r["percent"])
        if r["percent"] <= 0:
            continue
        if not r["pci"]:
            unknown.add(r["luid"])
        elif r["type"].startswith(("3d", "compute", "graphics")):
            frame = activity[r["pci"]]
            frame[r["sample"]] = max(frame.get(r["sample"], 0), r["percent"])
    candidates = sorted(activity)
    # Require activity on one unique physical address over at least two intervals.
    single = (candidates[0] if not unknown and len(candidates) == 1
              and len(activity[candidates[0]]) >= 2 else None)
    return {
        "single_render_pci": single, "unmapped_active_luids": sorted(unknown),
        "render_active_samples": {pci: len(v) for pci, v in activity.items()},
        "engines": [{"pci": pci, "luid": luid, "type": kind, "engine": index,
                     "samples": len(v), "active": sum(p > 0 for p in v),
                     "peak_percent": max(v), "mean_percent": sum(v)/len(v)}
                    for (pci, luid, kind, index), v in engines.items() if max(v) > 0],
    }


def bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


class FormattedValue(C.Structure):
    _fields_ = [("status", W.DWORD), ("value", C.c_double)]


class Item(C.Structure):
    _fields_ = [("name", W.LPWSTR), ("counter", FormattedValue)]


class EngineCounter:
    def __init__(self):
        dll = C.WinDLL("pdh", use_last_error=True)
        handle, dword = W.HANDLE, W.DWORD
        open_query = bind(dll, "PdhOpenQueryW", dword, W.LPCWSTR, C.c_size_t, C.POINTER(handle))
        add = bind(dll, "PdhAddEnglishCounterW", dword, handle, W.LPCWSTR, C.c_size_t, C.POINTER(handle))
        self.collect = bind(dll, "PdhCollectQueryData", dword, handle)
        self.read = bind(dll, "PdhGetFormattedCounterArrayW", dword, handle, dword,
                         C.POINTER(dword), C.POINTER(dword), C.c_void_p)
        self.release = bind(dll, "PdhCloseQuery", dword, handle)
        self.query, self.counter = handle(), handle()
        self.check(open_query(None, 0, C.byref(self.query)), "open")
        try:
            self.check(add(self.query, COUNTER, 0, C.byref(self.counter)), "add")
            self.check(self.collect(self.query), "initial collect")
        except Exception:
            self.close()
            raise

    @staticmethod
    def check(code, op):
        if code:
            raise OSError(f"PDH {op} failed (0x{code:08X}). Check GPU Engine counter permissions.")

    def sample(self):
        self.check(self.collect(self.query), "collect")
        size, count = W.DWORD(), W.DWORD()
        data = None
        for _ in range(4):
            rc = self.read(self.counter, 0x200, C.byref(size), C.byref(count), data)
            if rc == 0x800007D2:  # PDH_MORE_DATA
                data = C.create_string_buffer(size.value)
                continue
            self.check(rc, "read")
            if data is None or count.value * C.sizeof(Item) > len(data):
                raise ValueError("Invalid PDH result size")
            return [(entry.name, entry.counter.value) for entry in
                    (Item * count.value).from_buffer(data)
                    if entry.counter.status in (0, 1) and entry.name]
        raise OSError("GPU counter set changed continuously")

    def close(self):
        self.release(self.query)


class ProcessEntry(C.Structure):
    _fields_ = [("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD),
                ("heap", C.c_size_t), ("module", W.DWORD), ("threads", W.DWORD),
                ("parent", W.DWORD), ("priority", W.LONG), ("flags", W.DWORD),
                ("exe", W.WCHAR * 260)]


class Processes:
    def __init__(self):
        k = C.WinDLL("kernel32", use_last_error=True)
        self.snapshot = bind(k, "CreateToolhelp32Snapshot", W.HANDLE, W.DWORD, W.DWORD)
        self.first = bind(k, "Process32FirstW", W.BOOL, W.HANDLE, C.POINTER(ProcessEntry))
        self.next = bind(k, "Process32NextW", W.BOOL, W.HANDLE, C.POINTER(ProcessEntry))
        self.open = bind(k, "OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
        self.path = bind(k, "QueryFullProcessImageNameW", W.BOOL, W.HANDLE, W.DWORD,
                         W.LPWSTR, C.POINTER(W.DWORD))
        self.close = bind(k, "CloseHandle", W.BOOL, W.HANDLE)
        self.wait = bind(k, "WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
        self.uptime_ms = bind(k, "GetTickCount64", C.c_ulonglong)

    def alive(self, handle):
        state = self.wait(handle, 0)
        if state not in (0, 258):
            raise C.WinError(C.get_last_error())
        return state == 258

    def child(self, parent, game):
        snap = self.snapshot(2, 0)  # TH32CS_SNAPPROCESS
        if snap == C.c_void_p(-1).value:
            raise C.WinError(C.get_last_error())
        try:
            item = ProcessEntry()
            item.size = C.sizeof(item)
            ok = self.first(snap, C.byref(item))
            while ok:
                if item.parent == parent and item.exe.lower() == "sb4-game.exe":
                    # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
                    handle = self.open(0x101000, False, item.pid)
                    if not handle:
                        raise C.WinError(C.get_last_error())
                    try:
                        buf = C.create_unicode_buffer(32768)
                        length = W.DWORD(len(buf))
                        if not self.path(handle, 0, buf, C.byref(length)):
                            raise C.WinError(C.get_last_error())
                        if Path(buf.value).resolve() != game.resolve():
                            raise ValueError("Unexpected sb4-game.exe path")
                        return item.pid, handle
                    except BaseException:
                        self.close(handle)
                        raise
                ok = self.next(snap, C.byref(item))
        finally:
            self.close(snap)
        return None


def preflight(counter, processes, inventory_path, cards):
    boot = time.time() - processes.uptime_ms() / 1000
    if inventory_path.stat().st_mtime < boot - 5:
        raise ValueError("DXGI inventory predates this Windows boot. Refresh the inventory.")
    time.sleep(0.5)
    counters = counter.sample()
    luids = {f"{int(m[2],16):08X}-{int(m[3],16):08X}" for name, _ in counters
             if (m := INSTANCE.fullmatch(name))}
    if not luids.intersection(cards):
        raise ValueError("No current GPU Engine LUID matched the DXGI inventory")
    return {"counter": COUNTER, "observed_luids": sorted(luids),
            "inventory": cards, "inventory_sha256": run.sha256(inventory_path)}


def monitor(counter, processes, info, interval, argv, args):
    out = run.RUNS / args.id
    if out.exists():
        raise FileExistsError(out)
    launcher = subprocess.Popen([sys.executable, "-B", str(Path(run.__file__).resolve()), *argv])
    start = time.monotonic()
    info.update({"identity_check_only": True, "launcher_pid": launcher.pid,
                 "interval_s": interval, "run": args.id, "passed": False})
    rows = []
    handle = None
    samples = 0
    try:
        while launcher.poll() is None:
            found = processes.child(launcher.pid, args.game)
            if found:
                pid, handle = found
                info["game_pid"] = pid
                break
            time.sleep(0.08)
        if not handle:
            raise RuntimeError("No verified sb4-game.exe child found")
        # Skip the first collection to exclude previous PID activity and seed new counters.
        counter.sample()
        with (out / "gpu-engine.csv").open("x", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=COLUMNS)
            writer.writeheader()
            while processes.alive(handle) and launcher.poll() is None:
                time.sleep(interval)
                if not processes.alive(handle):
                    break
                values = counter.sample()
                if not processes.alive(handle):
                    break
                seconds = round(time.monotonic() - start, 6)
                samples += 1
                for name, value in values:
                    row = identify(name, pid, info["inventory"], value)
                    if row is not None:
                        row.update(sample=samples, seconds=seconds)
                        rows.append(row)
                        writer.writerow(row)
                stream.flush()
    except Exception as exc:
        info["error"] = str(exc)
    finally:
        if handle:
            processes.close(handle)
        # The unmodified launcher retains its normal game timeout and cleanup policy.
        info["launcher_exit_code"] = launcher.wait()
        info["samples"] = samples
        info.update(summarize(rows))
        info["passed"] = (info["launcher_exit_code"] == 0 and not info.get("error")
                          and info["single_render_pci"] is not None)
        if out.is_dir():
            with (out / "gpu-monitor.json").open("x", encoding="utf-8") as stream:
                json.dump(info, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
    print(json.dumps({k: info.get(k) for k in ("run", "passed", "game_pid", "samples",
          "single_render_pci", "render_active_samples", "error")}))
    return 0 if info["passed"] else 1


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--probe", action="store_true", help="Read counters without launching the game")
    parser.add_argument("--inventory", type=Path, default=DEFAULT_INVENTORY)
    parser.add_argument("--interval", type=float, default=0.5, help="Seconds between samples")
    sep = argv.index("--") if "--" in argv else len(argv)
    opts = parser.parse_args(argv[:sep])
    rest = argv[sep+1:]
    if opts.probe == bool(rest) or not 0.1 <= opts.interval <= 5:
        parser.error("Use --probe or -- <run.py arguments>, with interval between 0.1 and 5")
    if not opts.probe:
        args = run.parse_args(rest)
        if args.mode == "check":
            parser.error("Choose --mode timing or capture. Do not mix audit samples into formal timing.")
    if os.name != "nt":
        raise ValueError("Windows required")
    cards = inventory(opts.inventory)
    processes = Processes()
    counter = EngineCounter()
    try:
        info = preflight(counter, processes, opts.inventory, cards)
        if opts.probe:
            print(json.dumps(info, indent=2))
            return 0
        return monitor(counter, processes, info, opts.interval, rest, args)
    finally:
        counter.close()


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"GPU identity audit failed: {error}")
