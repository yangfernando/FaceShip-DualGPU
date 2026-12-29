"""Offline timing decomposition, not an acceptance test.

python -B tools/p66/baseline.py [ID ...] [--out FILE]
With no IDs, read the four approved P6.5 frozen + continuous pairs.
Use evaluate(name, start=4500, seconds=180) for a compatible diagnostic run.
"""
import argparse
from collections import Counter
import csv
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import statistics
import sys

RUNS = Path(__file__).resolve().parents[2]/"runs"
DEFAULTS = [item for level in ("cove","sky","lava","hub") for item in
            ("p64-fixed-01" if level=="sky" else f"p65-{level}-fixed-01",f"p65-{level}-soak-01")]
NOTES = [
    "All durations are microseconds unless marked otherwise. Percentiles use nearest ranks.",
    "GPU outer gap = delta of adjacent primary gpu_end_us minus this gpu_us and image_wait_us. "
    "All draws count, including unshown ones. Never bridge fixed blocks. This is not device idle time.",
    "Primary before/after P3 use the primary renderer's timestamp domain, with about 3 us CSV quantization. "
    "After includes image acquisition and remaining raster. P3 local spans the bounce dispatch(es); "
    "tail ends at the graphics join. Worker time outside that scope is not covered in live runs.",
    "Fixed P4 pre/bounce/post are trace scopes. The middle scope includes submissions and join. "
    "P41 bounce_N uses individual graphics tick pairs. DMA can overlap, do not add it to graphics.",
    "Host merge_submit contains ready_wait. The residual is recording/submission overhead, not solely vkQueueSubmit. "
    "consume_wait is separate. Both waits are inside renderer CPU time, distinct from frames.csv wait_us.",
    "P5 logic/present share the runtime clock. CSV arrival/draw/thread rows use the frame log clock. "
    "No wall time minus GPU clock or timestamps from different adapters. Presentation is not scan-out.",
    "No interpolation is observed when 0<t<1 pictures stop. The logs do not count hypothetical lost refreshes. "
    "Correlations and slow groups are descriptive, not causal.",
    "Logic interval pairs by game sequence number, not renderer timestamps. Thread handovers have no "
    "frame ID and are aggregated separately, by their CSV end stamp. Thread data in P6.5 live runs "
    "was not previously hashed. Hashes below bind this diagnostic to the files read here.",
]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()


def fields(line):
    return dict(word.split("=",1) for word in line.split()[1:])


def dist(values):
    v = sorted(values)
    if not v:
        return {"n":0}
    require(all(math.isfinite(x) for x in v), "nonfinite timing")
    out = dict(n=len(v),mean=statistics.fmean(v),minimum=v[0],maximum=v[-1])
    out.update({f"p{q}":v[(len(v)*q-1)//100] for q in (50,95,99)})
    return {k:round(x,4) for k,x in out.items()}


def intervals(seq):
    values = [b-a for a,b in zip(seq,seq[1:])]
    require(values and min(values)>=0 and max(values)>0,"invalid cadence")
    return dict(count=len(seq),hz=round(1e6/statistics.fmean(values),4),interval_us=dist(values))


def csv_rows(path):
    with path.open(encoding="utf-8-sig",newline="") as file:
        yield from csv.DictReader(file)


def frame(index, row, prior):
    values = {k:int(row[k]) for k in ("game_frame","shown","start_us","end_us","gpu_end_us",
              "gpu_us","image_wait_us","cpu_us","wait_us","present_us","blend_us","draws",
              "pipeline_us","upload_bytes")}
    d = dict(values,row=index)
    d["cpu_span_us"] = d["end_us"]-d["start_us"]
    require(d["gpu_us"]>0 and d["gpu_end_us"]>0 and d["cpu_span_us"]>=0 and d["image_wait_us"]>=0,
            f"missing frame timestamps at row {index}")
    if prior is not None:
        require(prior["row"]+1==index,"non-contiguous frame rows")
        d["gpu_completion_us"] = d["gpu_end_us"]-prior["gpu_end_us"]
        d["gpu_outer_gap_us"] = d["gpu_completion_us"]-d["gpu_us"]-d["image_wait_us"]
        d["cpu_outer_gap_us"] = d["start_us"]-prior["end_us"]
        require(d["gpu_completion_us"]>0 and d["gpu_outer_gap_us"]>=-3,
                f"unusable adjacent GPU timestamps at {index}")
    return d


def delta(a,b,bits,period):
    require(1<=bits<=64 and 0<period<=1e6 and 0<=a<2**64 and 0<=b<2**64,"bad GPU properties")
    us = ((b-a) % (1<<bits))*period/1000
    require(0<=us<1e7,"invalid GPU interval")
    return us


def end_distance(tick, end_us, bits, period):
    # Do not first convert a ~1.8e18 ns timestamp to float.
    num, den = period.as_integer_ratio()
    wrap = (1<<bits)*num
    value = (end_us*1000*den - tick*num + wrap//2) % wrap - wrap//2
    return value / (1000*den)


def bridge(d, r):
    require(d["game_frame"]==int(r["game_frame"]) and "trace" not in d,"unpaired bridge")
    d.update(trace=int(r["trace_frame"]), split_y=int(r["split"]), payload_bytes=int(r["bytes"]))
    d.update({k:float(r[k]) for k in ("merge_submit_us","ready_wait_us","consume_wait_us","host_wait_us")})
    d["merge_other_us"] = d["merge_submit_us"]-d["ready_wait_us"]
    d["cpu_ex_host_wait_us"] = d["cpu_us"]-d["host_wait_us"]
    require(d["merge_other_us"]>=-.002 and abs(d["host_wait_us"]-d["ready_wait_us"]-d["consume_wait_us"])<.002,
            "inconsistent host accounting")


def attach(d,tag,r):
    role = ("primary","worker")[int(r["worker"])]
    bits, period = int(r["bits"]),float(r["period_ns"])
    require(d["trace"]==int(r["trace_frame"]) and int(r.get("game_frame",d["game_frame"]))==d["game_frame"],
            "incorrect trace serial or scene frame")
    if tag=="p41-dma":
        ticks = list(map(int,r["bounce_ticks"].split(",")))
        n = int(r["segments"]) if role=="worker" else 1
        require(len(ticks)==2*n and n>0,"incorrect bounce segment count")
        spans = [delta(a,b,bits,period) for a,b in zip(ticks[::2],ticks[1::2])]
        require(abs(sum(spans)-float(r["bounce_us"]))<1e-5,"bounce total differs")
        metrics = {f"bounce_{i}_us":v for i,v in enumerate(spans)}
        metrics["dispatch_us"] = sum(spans)
        metrics["inter_band_us"] = sum(delta(a,b,bits,period) for a,b in zip(ticks[1::2],ticks[2::2]))
    else:
        keys = ("local","tail") if tag=="p3-timing" else ("pre","bounce","post")
        ticks = [int(r[f"tick{i}"]) for i in range(len(keys)+1)]
        metrics = {}
        for key,a,b in zip(keys,ticks,ticks[1:]):
            us = delta(a,b,bits,period)
            require(abs(us-float(r[key+"_us"]))<1e-5,"inconsistent graphics time")
            metrics[("p3_" if tag=="p3-timing" else "p4_")+key+"_us"] = us
        if role=="primary" and tag=="p3-timing":
            after = end_distance(ticks[2],d["gpu_end_us"],bits,period)
            before = d["gpu_us"]+d["image_wait_us"]-after-sum(metrics.values())
            require(min(after,before)>=-3, f"P3 markers outside renderer row {d['row']}")
            metrics.update(before_p3_us=before,after_p3_us=after)
    for k,v in metrics.items():
        name = f"{role}_{k}"
        require(name not in d,"duplicate GPU timing")
        d[name] = v


def summary(rows):
    require(rows, "no samples")
    names = sorted({k for d in rows for k in d if k.endswith("_us") and k not in
                   ("start_us","end_us","gpu_end_us","stamp_us")} | {"draws","upload_bytes"})
    return {k:dist(d[k] for d in rows if k in d) for k in names if any(k in d for d in rows)}


def associations(rows, metric):
    paired = [d for d in rows if metric in d]
    if len(paired)<3:
        return {}
    x = [r[metric] for r in paired]
    high = dist(x)["p95"]
    result = {}
    for k in ("gpu_outer_gap_us","gpu_us","cpu_outer_gap_us","cpu_us","wait_us","present_us",
              "merge_submit_us","ready_wait_us","host_wait_us","cpu_ex_host_wait_us","logic_interval_us",
              "arrival_delay_us","primary_before_p3_us","primary_after_p3_us","primary_p3_tail_us",
              "primary_dispatch_us","worker_dispatch_us","worker_p3_tail_us","draws","split_y","payload_bytes"):
        if k==metric or not all(k in r for r in paired):
            continue
        y = [r[k] for r in paired]
        if min(x)==max(x) or min(y)==max(y):
            continue
        slow = [b for a,b in zip(x,y) if a>=high]
        if slow:
            result[k] = dict(pearson=round(statistics.correlation(x,y),4),
                mean=round(statistics.fmean(y),4),at_or_above_p95_mean=round(statistics.fmean(slow),4))
    return dict(metric=metric,n=len(x),p95=high,features=result)


def trace_summary(rows):
    require(rows and all(all(f"{role}_{key}_us" in d for role in ("primary","worker")
            for key in ("p3_local","p3_tail","dispatch")) for d in rows), "unretired dual trace")
    for d in rows:
        for role in ("primary","worker"):
            d[role+"_local_other_us"] = d[role+"_p3_local_us"]-d[role+"_dispatch_us"]
    return dict(count=len(rows),times=summary(rows),split_y=dict(Counter(d["split_y"] for d in rows)),
                bytes=dist(d["payload_bytes"] for d in rows))


def frozen_stage(csv_data, stage, events):
    blocks, identity, transfers, timestamps = {}, {}, {}, []
    dual = int(stage["dual"])
    for tag,r in events:
        if tag=="p4-block":
            b = int(r["block"])
            require(b not in blocks and int(r["offscreen"])==1 and int(r["devices"])==1+dual,"wrong block")
            blocks[b] = r
        elif tag=="p4-trace" and r["worker"]=="0":
            key = int(r["block"]),int(r["draw"])
            require(key not in identity, "duplicate trace")
            identity[key] = int(r["trace_frame"])
        elif tag=="p3-bridge":
            n = int(r["trace_frame"])
            require(n not in transfers,"duplicate transfer")
            transfers[n]=r
        elif tag in ("p4-gpu","p41-dma","p3-timing"):
            timestamps.append((tag,r))
    require(set(blocks)==set(range(4)),"expected warmup plus three measured blocks")
    draws, measured, groups = {}, [], []
    for b,block in sorted(blocks.items()):
        prior = None
        count = int(block["draws"])
        if b:
            groups.append(dict(block=b,draws=count,wall_fps=count*1e9/int(block["wall_ns"]),
                               net_fps=count*1e9/int(block["elapsed_ns"])))
        for i in range(count):
            index = int(block["first_row"])+i
            d = frame(index,csv_data[index],prior)
            prior = d
            require(d["game_frame"]==int(block["game_frame"]) and not d["shown"], "wrong frozen frame")
            n = identity[b,i]
            require(n not in draws, "duplicate trace serial")
            if dual:
                bridge(d,transfers[n])
            else:
                d["trace"]=n
            d.update(block=b,draw=i)
            draws[n]=d
            if b:
                measured.append(d)
    require(len(draws)==len(identity) and len(draws)*dual==len(transfers),"extra fixed captures")
    first = min(draws)
    for tag,r in timestamps:
        n = int(r["trace_frame"])
        # A previous live frame's P3 timestamp can retire in the first
        # frozen warmup. Its serial precedes the first frozen draw.
        if tag=="p3-timing" and n<first:
            continue
        attach(draws[n],tag,r)
    require(all("primary_p4_pre_us" in d and (not dual or "worker_p4_pre_us" in d) for d in measured),
            "missing fixed pre/post timestamps")
    summary_out = trace_summary(measured) if dual else dict(count=len(measured),times=summary(measured))
    return dict(**summary_out,blocks=groups,load=associations(measured,"gpu_completion_us"))


def fixed(folder):
    csv_data = list(csv_rows(folder/"frames.csv"))
    stages, active, rows = {}, None, []
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as log:
        for line in log:
            if line.startswith("[p64-stage] "):
                require(active is None, "unfinished stage")
                active,rows = fields(line),[]
            elif active and line.startswith("[p41-stage-end] "):
                name = active["name"]
                require(name not in stages and fields(line)["index"]==active["index"],"invalid stage indices")
                stages[name]=frozen_stage(csv_data,active,rows)
                active = None
            elif active and line.startswith(("[p4-block] ","[p4-trace] ","[p4-gpu] ","[p3-bridge] ",
                                             "[p3-timing] ","[p41-dma] ")):
                rows.append((line.partition(" ")[0][1:-1],fields(line)))
    require(stages and active is None, "no complete fixed stages")
    return dict(kind="fixed",stages=stages)


def read_live(folder, start, duration):
    # p4-raster is emitted once per paired draw, including offscreen work.
    # Match ordinally, never by game_frame alone (one-to-many with interpolation).
    draws, shown, traces, logic, pace = [],[],{},[],[]
    prior = first = row = None
    before_interpolated = 0
    csv_data = iter(csv_rows(folder/"frames.csv"))
    seq = index = 0
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as log:
        for line in log:
            if line.startswith("[p4-raster] "):
                raw = next(csv_data)
                require(int(raw["game_frame"])==int(fields(line)["game_frame"]), "CSV/raster mismatch")
                if int(raw["game_frame"])>=start:
                    row = frame(index,raw,prior)
                    prior = row
                    draws.append(row)
                index += 1
            elif line.startswith("[p3-bridge] ") and row is not None:
                bridge(row,fields(line))
                require(row["trace"] not in traces,"duplicate live trace")
                traces[row["trace"]]=row
            elif line.startswith(("[p3-timing] ","[p41-dma] ")) and row is not None:
                r = fields(line)
                d = traces.get(int(r["trace_frame"]))
                if d is not None:
                    attach(d,line.partition(" ")[0][1:-1],r)
            elif line.startswith("[p5-logic] "):
                r = fields(line)
                require(int(r["seq"])==len(logic)+1,"logic sequence gap")
                logic.append(int(r["us"]))
            elif line.startswith("[pace] "):
                pace.append(dict(after_game=int(raw["game_frame"]) if index else 0,
                                 message=line.strip()[7:]))
            elif line.startswith("[p5-present] "):
                seq += 1
                p=fields(line)
                require(int(p["seq"])==seq and int(p["game_frame"])==int(raw["game_frame"]),"present drift")
                if row is None:
                    before_interpolated += int(p["interpolated"])
                    continue
                require(row["shown"] and "stamp_us" not in row and int(p["fg"])==0 and
                        bool(int(p["traced"]))==("trace" in row),"bad shown trace")
                row.update(stamp_us=int(p["us"]),interpolated=int(p["interpolated"]),reused=int(p["reused"]))
                if first is None:
                    first = row["stamp_us"]
                if row["stamp_us"]<first+duration:
                    if shown:
                        row["presentation_interval_us"] = row["stamp_us"]-shown[-1]["stamp_us"]
                    shown.append(row)
    require(next(csv_data,None) is None and first is not None and
            all(d["shown"]==int("stamp_us" in d) for d in draws), "incomplete frame evidence")
    require(max(d.get("stamp_us",0) for d in draws)>=first+duration, "incomplete live window")
    selected = draws[shown[0]["row"]-draws[0]["row"]:shown[-1]["row"]-draws[0]["row"]+1]
    for key in ("gpu_completion_us","gpu_outer_gap_us","cpu_outer_gap_us"):
        selected[0].pop(key,None)
    return selected,shown,logic,pace,before_interpolated


def live_window(rows, shown, logic, duration):
    begin = shown[0]["stamp_us"]
    fresh = [d for d in shown if "trace" in d]
    updates = [us for us in logic if begin<=us<begin+duration]
    counts = dict(interpolated=sum(r["interpolated"] for r in shown),
                  reused=sum(r["reused"] for r in shown),traced=len(fresh))
    counts.update(unshown=len(rows)-len(shown),shown=len(shown),
                  unique_presented_games=len({d["game_frame"] for d in shown}))
    longest = current = 0
    for d in shown:
        current = 0 if d["interpolated"] else current+1
        longest = max(longest,current)
    return dict(start_us=begin,end_exclusive_us=begin+duration,first_game=shown[0]["game_frame"],
                last_game=shown[-1]["game_frame"],counts=counts,longest_noninterpolated_run=longest,
                present=intervals([d["stamp_us"] for d in shown]),logic=intervals(updates),
                traced_present=intervals([d["stamp_us"] for d in fresh]))


def predicted_hold(arrivals, behind=None):
    """Reconstruct window/mod.rs start_time for interpolated native behind mode.

    Lead history is populated even before switching to one picture per game
    update. CSV times are rounded to microseconds. The result is a model of
    the requested start, not a measured sleep or available speedup.
    """
    leads, waits = [], {}
    for r in arrivals:
        if not r["due_us"]:
            continue
        lead = int(r["due_us"])-int(r["received_us"])
        leads = (leads+[lead])[-120:]
        ordered = sorted(leads)
        i = len(ordered)-1
        game = int(r["game_frame"])
        share = .01 if behind is None or behind.get(game,True) else .05
        usual = max(ordered[int(i*share)], ordered[i//2]-8000)
        usual = min(50_000,max(-50_000,usual))
        waits[game] = min(50_000,max(0,lead-usual))
    return waits


def pacing_model(arrivals, rows, window, events):
    earlier = [p for p in events if p["after_game"] < window["first_game"]]
    changed = any(window["first_game"] <= p["after_game"] < window["last_game"] for p in events)
    count = window["counts"]
    if not earlier or changed or "one picture of a game frame is all" not in earlier[-1]["message"] or (
            count["interpolated"] or count["unshown"] or count["traced"]!=count["shown"] or
            count["unique_presented_games"]!=count["shown"]):
        return dict(applicable=False,reason="not continuously in native one-picture mode")
    waits = predicted_hold(arrivals.values())
    paired = []
    for d in rows[1:]:
        g = d["game_frame"]
        if g not in waits:
            continue
        observed = d["arrival_delay_us"]
        paired.append(dict(requested_hold_us=waits[g],arrival_delay_us=observed,
                           remaining_us=observed-waits[g],gpu_outer_gap_us=d["gpu_outer_gap_us"],
                           cpu_outer_gap_us=d["cpu_outer_gap_us"]))
    require(paired,"no due stamps for modelling")
    x = [r["requested_hold_us"] for r in paired]
    correlations = {}
    for k in ("arrival_delay_us","gpu_outer_gap_us","cpu_outer_gap_us"):
        y = [r[k] for r in paired]
        if min(x)!=max(x) and min(y)!=max(y):
            correlations[k] = round(statistics.correlation(x,y),6)
    return dict(applicable=True,source="renderer window/mod.rs start_time, behind=true",
                note="Estimated target from frame-log lead times. Not measured idle time or recoverable FPS.",
                pairs=len(paired),excluded=len(rows)-len(paired),times=summary(paired),
                requested_hold_pearson=correlations)


def verify_probe(lines, arrivals, window, mode):
    """Compare release policy with reconstructed leads even when behind changes."""
    spec = importlib.util.spec_from_file_location("_p66_baseline_probe",Path(__file__).with_name("pace_probe.py"))
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    records = {}
    last_release = 0
    for line in lines:
        if not line.startswith("[p66-pace]"):
            continue
        r = probe.parse(line)
        g = r["game_frame"]
        require(r["mode"]==mode and g == len(records)+1 and g in arrivals,
                f"missing or incorrect pacing event {g}")
        require(r["release_us"]>=last_release and r["interpolating"] and
                not (r["fast"] or r["fixed"] or r["frozen"] or r["vr"]),f"not native pacing at {g}")
        records[g] = r
        last_release = r["release_us"]
    require(records.keys()==arrivals.keys(), "pacing event/arrival coverage")
    predicted = predicted_hold(arrivals.values(),{g:r["behind"] for g,r in records.items()})
    selected, transitions = [], []
    for g,r in records.items():
        if not window["start_us"] <= r["release_us"] < window["end_exclusive_us"]:
            continue
        a = arrivals[g]
        # A duration from the renderer log and one from the runtime log.
        # release happens before log_arrival. Only durations are compared.
        observed = int(a["at_us"])-int(a["received_us"])
        planned, applied, actual, held = (r[k] for k in ("planned_us","applied_us","actual_us","held_us"))
        eligible = r["behind"] and r["due"]
        require(bool(a["due_us"])==bool(r["due"]) and r["eligible"]==eligible and
                abs(predicted.get(g,0)-planned)<=3, f"pacing deadline differs at {g}")
        require(applied==(0 if mode=="immediate" and eligible else planned) and
                0<=held<=actual<=observed+2 and (not r["held"] or applied>0),
                f"invalid applied or elapsed hold at {g}")
        if eligible and r["show"] and not any(r[k] for k in ("split","modal","minimized")):
            require(actual+1>=applied, f"prematurely released eligible frame {g}")
        if selected and r["behind"]!=selected[-1]["behind"]:
            transitions.append(dict(game_frame=g,behind=r["behind"]))
        selected.append(dict(game_frame=g,behind=r["behind"],eligible=eligible,held=r["held"],
            predicted_us=predicted.get(g,0),planned_us=planned,applied_us=applied,actual_us=actual,
            held_us=held,arrival_delay_us=observed,release_to_arrival_us=observed-actual,
            model_error_us=planned-predicted.get(g,0)))
    require(selected and last_release>=window["end_exclusive_us"],"incomplete pacing window")
    def group(group_rows):
        return dict(n=len(group_rows),held_frames=sum(r["held"]>0 for r in group_rows),
                    holds=sum(r["held"] for r in group_rows),times=summary(group_rows) if group_rows else {})
    return dict(mode=mode,scope="P5 runtime window, filtered by release_us (before presentation)",
                first_game=selected[0]["game_frame"],last_game=selected[-1]["game_frame"],
                transitions=transitions,all=group(selected),
                eligible=group([r for r in selected if r["eligible"]]),
                other=group([r for r in selected if not r["eligible"]]))


def live(folder,start,seconds,pace_model=False):
    duration = int(seconds*1e6)
    rows,shown,logic,pace,before = read_live(folder,start,duration)
    window = live_window(rows,shown,logic,duration)
    arrivals = {int(r["game_frame"]):r for r in csv_rows(folder/"frames.csv.game.csv")}
    for d in rows:
        g = d["game_frame"]
        a = arrivals[g]
        d["arrival_delay_us"] = int(a["at_us"])-int(a["received_us"])
        d["pair_us"] = int(a["pair_us"])
        if 1<g<=len(logic):
            d["logic_interval_us"]=logic[g-1]-logic[g-2]
    # Handovers have no game_frame ID. Report separately in the corresponding
    # renderer wall-time interval rather than inventing a per-picture join.
    thread = [dict(blocked_us=int(r["end_us"])-int(r["begin_us"]),
                   guest_idle_us=int(r["idle_us"]),game_busy_us=int(r["busy_us"]))
              for r in csv_rows(folder/"frames.csv.thread.csv")
              if rows[0]["start_us"]<=int(r["end_us"])<=rows[-1]["end_us"]]
    fresh = [d for d in shown if "trace" in d]
    at_start = [p for p in pace if p["after_game"]<window["first_game"]]
    inside = [p for p in pace if window["first_game"]<=p["after_game"]<=window["last_game"]]
    bins = []
    for second in range(0,seconds,10):
        begin = window["start_us"]+second*1_000_000
        end = min(begin+10_000_000,window["end_exclusive_us"])
        group = [d for d in shown if begin<=d["stamp_us"]<end]
        hist = {k:dist(d[k] for d in group if k in d) for k in (
            "presentation_interval_us","gpu_outer_gap_us","cpu_outer_gap_us","gpu_us",
            "primary_before_p3_us","primary_dispatch_us","worker_dispatch_us","ready_wait_us","draws")}
        bins.append(dict(second=second,n=len(group),interpolated=sum(d["interpolated"] for d in group),
                         traced=sum("trace" in d for d in group),stats=hist))
    worst = sorted(shown[1:],key=lambda d:d["presentation_interval_us"],reverse=True)[:5]
    details = {}
    if pace_model:
        details["start_time_model"] = pacing_model(arrivals,rows,window,pace)
        mode = read(folder/"plan.json")["env"].get("SB4_P66_PACE")
        if mode in ("observe","immediate"):
            with (folder/"game.log").open(encoding="utf-8",errors="replace") as log:
                details["pace_probe"] = verify_probe(log,arrivals,window,mode)
    return dict(kind="live",window=window,prior_interpolated=before,pace_at_entry=at_start[-1:] or None,
                pacing_changes=len(inside),pace_samples=inside[:10],all_draws=summary(rows),
                handovers=summary(thread) if thread else {},fresh=trace_summary(fresh),
                load=associations(fresh,"presentation_interval_us"),
                gap_load=associations(fresh,"gpu_outer_gap_us"),worst=worst,bins=bins,**details)


def evaluate(name, start=4500, seconds=180, pace_model=False):
    """Read an existing run. Accept compatible P6.6 logs via the common P3/P4/P41/P5 fields."""
    folder = (RUNS/name).resolve()
    require(folder.parent==RUNS.resolve() and folder.name==name and start>0 and seconds>0,
            "bad run or window")
    plan, report = (read(folder/file) for file in ("plan.json","report.json"))
    a = plan["options"]
    require(a["id"]==name and report["passed"] is True and report["dual"] is True
            and plan["build"]["exe"]==plan["exe_sha256"] and not a.get("frames")
            and a.get("fg",0)==0 and a.get("upscale","off")=="off" and not a.get("audit"),
            "expected a successful native dual run without captures")
    frozen = report.get("schema","").endswith(".frozen.v1")
    files = ["plan.json","report.json","game.log","frames.csv"]
    stability = None
    expected = report.get("digests",{})
    if not frozen:
        files += ["frames.csv.thread.csv","frames.csv.game.csv"]
        if (folder/"stability.json").exists():
            stability = read(folder/"stability.json")
            require(stability["passed"] is True and stability["run"]==name and stability["route"]==a["route"],
                    "unverified soak")
            files.append("stability.json")
            expected = stability["sha256"]
    if (folder/"scene.json").exists():
        files.append("scene.json")
    stamps = {f:(folder/f).stat().st_mtime_ns for f in files}
    hashes = {f:sha(folder/f) for f in files}
    for f,h in hashes.items():
        if f in expected:
            require(expected[f]==h, f"changed {name}/{f}")
    confirmed = False
    if "scene.json" in files:
        evidence = read(folder/"scene.json")
        require(evidence["log_sha256"]==hashes["game.log"] and evidence["route"]==a["route"]
                and evidence["exe_sha256"]==plan["exe_sha256"],"wrong scene binding")
        confirmed = evidence["confirmed"] is True
    if name in DEFAULTS:
        require(confirmed and all(f in expected for f in ("game.log","frames.csv","plan.json"))
                and (a["width"],a["paths"],a["rate"])==(3840,4,1),
                "missing P6.5 provenance or native budget")
    result = fixed(folder) if frozen else live(folder,start,seconds,pace_model)
    if stability and (start,seconds)==(4500,180):
        baseline = stability["statistics"]["first_180_seconds"]
        actual = result["window"]
        require(baseline["complete"] and baseline["present"]["start_us"]==actual["start_us"]
                and all(baseline[k]["n"]==actual[k]["count"] for k in ("present","logic","traced_present"))
                and all(actual["counts"][k]==v for k,v in baseline["counts"].items()),
                "window does not match P6.5")
    require(stamps=={f:(folder/f).stat().st_mtime_ns for f in files},"run changed during replay")
    return dict(id=name,route=a["route"],scene_confirmed=confirmed,exe_sha256=plan["exe_sha256"],
                hashes=hashes,**result)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="*")
    parser.add_argument("--out",type=Path,help="write detailed JSON, refuse to overwrite differing data")
    parser.add_argument("--start",type=int,default=4500,help="first presented game frame in live runs")
    parser.add_argument("--seconds",type=int,default=180,help="duration in live runtime timestamp domain")
    parser.add_argument("--pace",action="store_true",help="model start_time in sustained one-picture windows")
    a = parser.parse_args(argv)
    results = []
    for name in a.ids or DEFAULTS:
        r = evaluate(name,a.start,a.seconds,a.pace)
        results.append(r)
        if r["kind"]=="fixed":
            t = r["stages"]["adaptive"]["times"]
            print(name,"adaptive GPU completion P50/P95/P99 us",
                  *(t["gpu_completion_us"][k] for k in ("p50","p95","p99")),end=" ")
        else:
            t = r["fresh"]["times"]
            w = r["window"]
            print(name,"logic/present Hz",w["logic"]["hz"],w["present"]["hz"],
                  "interpolated",w["counts"]["interpolated"],end=" ")
        print("fresh mean GPU/outer gap/host wait us",
              *(t[k]["mean"] for k in ("gpu_us","gpu_outer_gap_us","host_wait_us")),flush=True)
        if "start_time_model" in r:
            print("  window start_time model",r["start_time_model"])
        if "pace_probe" in r:
            probe = r["pace_probe"]
            eligible = probe["eligible"]
            print("  probe",probe["mode"],"eligible",eligible["n"],"held",eligible["held_frames"],
                  "switches",len(probe["transitions"]),"eligible mean planned/applied/actual/held us",
                  *(eligible["times"].get(k,{}).get("mean") for k in
                    ("planned_us","applied_us","actual_us","held_us")))
    if a.out:
        data = json.dumps(dict(schema="faceship.p66.baseline.v1",notes=NOTES,runs=results),
                          indent=2,allow_nan=False)+"\n"
        if a.out.exists():
            require(read(a.out)==json.loads(data),f"different existing file: {a.out}")
        else:
            with a.out.open("x",encoding="utf-8") as file:
                file.write(data)


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError,StopIteration) as error:
        sys.exit(f"FAIL: {error}")
