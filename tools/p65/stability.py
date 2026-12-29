"""Verify an unmodified P6.4 interpolated live run, offline and in bounded memory.

python -B tools/p65/stability.py ID [ID ...] --min-seconds 180

The in-stage window begins with the first real present at game frame >=4500.
Presentation here means the renderer submitted a shown image. Physical screen
scan-out and pixel equality cannot be inferred from these timing logs.
"""
import argparse
from collections import Counter, defaultdict, deque
import csv
import hashlib
import heapq
import json
import math
from pathlib import Path
import re
import sys

from stability_trace import TAGS, TraceVerifier, fields, match, p64, require

ROOT = p64.ROOT
RUNS = ROOT / "runs"
START = 4500
STAGES = dict(sky="IslandFleetGalaxy", hub="MarioFaceShipGalaxy",
              lava="KachikochiLavaGalaxy", cove="StarCreekGalaxy")
FILES = ("plan.json", "report.json", "game.log", "settings.toml", "frames.csv", "frames.csv.game.csv",
         "probe.json", "probe.status.json")
THRESHOLDS = (33333, 50000, 100000, 250000, 1000000)
PRESSES = tuple(range(4500,15301,180))


def soak_inputs(route):
    extra = ["--stick", "0,0@f4440"] if route == "cove" else []
    for frame in PRESSES:
        extra.extend(["--press",f"A@f{frame}"])
    return extra


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read(path):
    def unique(items):
        require(len(items)==len(dict(items)), f"duplicate JSON key in {path}")
        return dict(items)
    return json.loads(path.read_text(encoding="utf-8-sig"),object_pairs_hook=unique)


class Hist:
    """Approximate quantiles in 10 us bins, then 1 ms bins above 100 ms."""
    def __init__(self):
        self.bins = Counter()
        self.n = 0
        self.total = 0.
        self.low, self.high = math.inf, -math.inf

    def add(self, x):
        require(math.isfinite(x) and abs(x) < 1e9, "unbounded timing value")
        self.n += 1
        self.total += x
        self.low, self.high = min(self.low,x), max(self.high,x)
        unit = 10 if abs(x) < 100000 else 1000
        self.bins[round(x/unit)*unit] += 1

    def result(self):
        if not self.n:
            return dict(n=0)
        summary = dict(n=self.n, mean=round(self.total/self.n,3), min=round(self.low,3), max=round(self.high,3))
        cumulative = 0
        for value,count in sorted(self.bins.items()):
            cumulative += count
            for q in (50,95,99):
                if 100*cumulative >= q*self.n:
                    summary.setdefault("p"+str(q), round(max(self.low,min(self.high,value)),3))
        return summary


class Pace:
    def __init__(self):
        self.first = self.last = None
        self.count = 0
        self.gaps = Hist()
        self.exceeded = {str(t):0 for t in THRESHOLDS}
        self.worst = []
        self.window = deque()
        self.slowest = None

    def add(self, us, game, **details):
        require(us >= 0 and (self.last is None or us >= self.last), "regressing clock")
        if self.first is None:
            self.first = us
        else:
            gap = us - self.last
            self.gaps.add(gap)
            for t in THRESHOLDS:
                self.exceeded[str(t)] += gap >= t
            item = (gap, self.count, dict(game_frame=game, us=us, gap_us=gap, **details))
            heapq.heappush(self.worst, item)
            if len(self.worst) > 12:
                heapq.heappop(self.worst)
        self.last = us
        self.count += 1
        while self.window and self.window[0] <= us-1_000_000:
            self.window.popleft()
        if us-self.first >= 1_000_000 and (self.slowest is None or len(self.window)<self.slowest["count"]):
            self.slowest = dict(count=len(self.window), before_game_frame=game, end_us=us)
        require(len(self.window)<10000, "implausible event rate")
        self.window.append(us)

    @property
    def span(self):
        return (self.last or 0) - (self.first or 0)

    def result(self):
        return dict(n=self.count, start_us=self.first, end_us=self.last,
                    hz=round((self.count-1)*1e6/self.span,4) if self.span else None,
                    interval_us=self.gaps.result(), gaps_at_least_us=self.exceeded,
                    worst_open_second=self.slowest,
                    longest_intervals=[item for _,_,item in sorted(self.worst,reverse=True)])


def check_launch(folder, plan, report):
    a = plan["options"]
    require(a["route"] in STAGES and a == report["requested"] and a["id"] == folder.name,
            "wrong route or mismatched request")
    match(a, dual=True, adaptive=True, legacy=False, direct=True, early=True, local_worker=True,
          width=3840, height=2160, paths=4, bounces=4, rate=1, interpolate=True, images=False,
          frames=None, fg=0, upscale="off", transfer="both", stale=None)
    match(plan,dual=True,fallback=None)
    match(report,passed=True,dual=True,mode="timing",exit_code=2,fallback=None,direct=True,early=True)
    require(p64.launch_mode(plan,report) == "p64" and not report["pt_errors"] and not report["pt_switches"],
            "unexpected renderer changes")
    match(plan["input"], game_id="SB4E01",entry="0x80004050",
          dol_sha256="abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281")
    expected = read(p64.build.BUILD / "manifest.json")
    require(plan["build"] == expected and expected["commit"] == p64.build.COMMIT and
            plan["exe_sha256"] == expected["exe"] == digest(p64.build.EXE), "build identity mismatch")
    cmd = plan["command"]
    target = STAGES[a["route"]] + ":1@f2620"
    require(Path(cmd[0]).resolve()==p64.build.EXE.resolve() and cmd[cmd.index("--stage")+1] == target
            and cmd[cmd.index("--timeout")+1]==str(a["seconds"]) and "--frame-log" in cmd
            and "--dump-from" not in cmd, "stage or timed launch mismatch")
    match(plan["env"], SB4_PT_DENOISE="1", SB4_PT_PATHS="4", SB4_PT_RATE="1", SB4_P4_BOUNCES="4",
          SB4_P5_FG="0", SB4_P5_LOG="1", SB4_P63="1",SB4_P62="1",SB4_P2_MIRROR="1", SB4_P3="1",
          SB4_P41_MODE="both", SB4_LOCAL_WORKER="1", SB4_P2_SPLIT=str(a["split"]))
    p5 = p64.p63.legacy.run
    args = argparse.Namespace(**a)
    scripted = p5.baseline.parse_args([folder.name, "--disc",str(ROOT/"inputs/DATA"),
        "--game",str(p64.build.EXE), "--width","1920", "--seconds",str(args.seconds),
        "--rate","1", "--mode","timing", "--new-file","--stage-anywhere",*p5.ROUTES[args.route]])
    scripted.paths = 4
    original, env = p5.baseline.launch_args(scripted,folder)
    original.extend(soak_inputs(a["route"]))
    require(p5.window_args(original,args)==cmd and all(plan["env"].get(k)==v for k,v in env.items()),
            "scripted route, save directory or frame log changed")
    require("SB4_P2_FRAMES" not in plan["env"] and plan["settings"] == p5.settings(args) ==
            (folder/"settings.toml").read_text(encoding="utf-8"),
            "readback or setting drift")
    require(plan["env"].get("SB4_CTL")==str(folder/"control.txt"),"unverified control channel")
    require(report["warp"]["requested"] == target, "requested stage mismatch")
    (dst,dst_id),(src,src_id) = (p64.p63.audit.DEVICES[::-1] if a["reverse"] else p64.p63.audit.DEVICES)
    match(read(folder/"probe.status.json"),exit_code=0,timeout=False,stdout_sha256=digest(folder/"probe.json"))
    probe = read(folder/"probe.json")
    common = dict(src=src,dst=dst,verify=True,frames=5,rate=1,segments=4,mode="import",width=3840,height=2160)
    match(report["probe"]["verify"], **common)
    match(probe, **common,src_uuid=src_id,dst_uuid=dst_id,slots=3)
    require(len(probe["results"])==5 and all(r["verified"] is True and r["frame"]==i
            for i,r in enumerate(probe["results"])), "GPU preflight failed")
    return a


def check_scene(folder, route, exe, log, chosen, shots):
    proof, png = folder/"scene.json", folder/"scene.png"
    if not proof.exists() or not png.exists():
        return dict(confirmed=False, reason="scene.json and scene.png are both required")
    s = read(proof)
    with png.open("rb") as f:
        require(f.read(8) == b"\x89PNG\r\n\x1a\n" and png.stat().st_size>100, "invalid scene PNG")
    match(s,confirmed=True,route=route,exe_sha256=exe,log_sha256=log)
    require(s["stage"] in (STAGES[route], STAGES[route]+":1@f2620") and
            chosen < s["frame"] < START and
            s.get("witness_frame",s["frame"]) in (shots["scene"]["frame"],shots["scene"]["written"]) and
            isinstance(s["evidence"],str) and s["evidence"].strip(),
            "scene attestation does not cover this stage before the window")
    image = digest(png)
    require(s.get("image_sha256",image)==image, "scene screenshot hash mismatch")
    result = dict(confirmed=True,attestation=s,image_sha256=image,scene_sha256=digest(proof),shots=shots)
    if "end" in shots:
        end = folder/"end.png"
        with end.open("rb") as f:
            require(f.read(8)==b"\x89PNG\r\n\x1a\n" and end.stat().st_size>100,"invalid end PNG")
        result["end_image_sha256"] = digest(end)
        require(s.get("end_frame",shots["end"]["frame"]) in (shots["end"]["frame"],shots["end"]["written"])
                and s.get("end_image_sha256",result["end_image_sha256"])==result["end_image_sha256"],
                "end attestation mismatch")
        result["end_confirmed"] = s.get("end_confirmed") is True
    return result


class Live:
    def __init__(self, opts, frames, games, start=START):
        self.opts, self.frames, self.games, self.start = opts, iter(frames), iter(games), start
        self.queues, self.devices = {}, {}
        self.hist = defaultdict(Hist)
        self.fixed_hist = defaultdict(Hist)
        self.fixed_present, self.fixed_fresh, self.fixed_logic = Pace(),Pace(),Pace()
        self.shots = {}
        self.presses = []
        self.fixed_counts = Counter()
        self.end_intervals = []
        self.events = Counter()
        self.at = Counter()
        self.logic, self.present, self.fresh = Pace(), Pace(), Pace()
        self.boot, self.boot_logic = Pace(), Pace()
        self.draw = None
        self.last_game = self.last_shown_game = self.last_picture = self.last_fresh = 0
        self.renderer = TraceVerifier(opts, self.queues, self.trace)
        self.detached, self.images = set(), set()
        self.cuts, self.pace, self.slowest = [], [], []
        self.sharing = Counter()
        self.chosen = 0
        self.wrap = None
        self.reuse_run = self.longest_reuse = 0

    def trace(self, f, metrics):
        g = f["p3-bridge"]["game_frame"]
        ctrl = f["p64-plan"]
        if ctrl["cut"] and self.chosen and g > self.chosen:
            self.events["cuts_after_warp"] += 1
            if len(self.cuts) < 24:
                self.cuts.append(g)
        if g < self.start:
            return
        self.at["traces"] += 1
        self.at["transfer_bytes"] += f["p3-bridge"]["bytes"]
        self.at["late_dma"] += metrics["primary_gap_us"]>0
        self.at["steps"] += ctrl["step"]!=0
        self.at["feedback"] += ctrl["feedback"]!=0
        self.at["cuts"] += ctrl["cut"]
        self.at["resets"] += ctrl["reset"]
        self.sharing[ctrl["percent"]] += 1
        for k,v in metrics.items():
            self.hist[k].add(v)
            if f["draw"].get("fixed"):
                self.fixed_hist[k].add(v)
        entry = dict(game_frame=g,trace_frame=ctrl["trace_frame"],split_percent=ctrl["percent"],
                     **{k:round(v,3) for k,v in metrics.items()})
        heapq.heappush(self.slowest,(metrics["trace_gpu_us"],ctrl["trace_frame"],entry))
        if len(self.slowest)>12:
            heapq.heappop(self.slowest)

    def raster(self, r):
        if self.draw is not None:
            require(self.draw["handled"] == self.draw["shown"], "missing presentation")
        frame = next(self.frames,None)
        g = r["game_frame"]
        require(frame is not None and g == int(frame["game_frame"]) and
                self.last_game <= g <= self.last_game+1, f"CSV/raster discontinuity at {g}")
        if g != self.last_game:
            game = next(self.games,None)
            require(game is not None and int(game["game_frame"])==g, "logic CSV discontinuity")
            self.last_game = g
        self.events["draws"] += 1
        self.draw = {k:int(frame[k]) for k in ("gpu_us","gpu_end_us","start_us","end_us","shown",
                                               "wait_us","cpu_us","present_us","pipeline_us","draws")}
        self.draw.update(game=g,trace=0,t=float(frame["t"] or -1),handled=0)
        require(self.draw["shown"] in (0,1) and self.draw["end_us"]>=self.draw["start_us"]
                and not frame["upscale_us"], f"invalid render record {g}")
        if g>=self.start:
            self.at["draws"] += 1
            self.at["unshown"] += not self.draw["shown"]

    def shown(self,r):
        d, g = self.draw, r["game_frame"]
        self.events["presented"] += 1
        require(d and d["shown"] and not d["handled"] and d["game"]==g, f"present without raster {g}")
        d["handled"] = 1
        match(r,seq=self.events["presented"],fg=0,armed=0,reported=0,status=0,
              traced=int(bool(d["trace"])),interpolated=int(0<float(r["t"])<1))
        require(abs(d["t"]-float(r["t"]))<=1e-6 and r["picture"]>=self.last_picture and
                r["reused"] in (0,1) and not (r["reused"] and r["traced"]),f"wrong picture {g}")
        self.last_picture = r["picture"]
        for k in ("traced","reused","interpolated"):
            self.events[k] += r[k]
        if g >= self.start:
            self.at["skipped_game_frames"] += max(0,g-self.last_shown_game-1) if self.last_shown_game>=self.start else 0
            self.at["additional_presents"] += g==self.last_shown_game
            self.at["presented"] += 1
            self.at["raster_only"] += not (r["traced"] or r["reused"])
            for k in ("traced","reused","interpolated"):
                self.at[k] += r[k]
            self.reuse_run = self.reuse_run+1 if r["reused"] else 0
            self.longest_reuse = max(self.longest_reuse,self.reuse_run)
            for k in ("gpu_us","cpu_us","wait_us","present_us","pipeline_us"):
                self.hist["shown_"+k].add(d[k])
            if r["traced"]:
                self.fresh.add(r["us"],g,trace_frame=d["trace"])
                self.at["games_with_fresh_trace"] += self.last_fresh != g
                self.last_fresh = g
        pace = self.present if g>=self.start else self.boot
        pace.add(r["us"],g,seq=r["seq"],trace_frame=d["trace"],reused=r["reused"],
                 interpolated=r["interpolated"],gpu_us=d["gpu_us"],cpu_us=d["cpu_us"],
                 wait_us=d["wait_us"],pipeline_us=d["pipeline_us"],present_us=d["present_us"])
        if g >= self.start:
            d["fixed"] = r["us"] < self.present.first + 180_000_000
            if d["fixed"]:
                self.fixed_present.add(r["us"],g,trace_frame=d["trace"])
                if r["traced"]:
                    self.fixed_fresh.add(r["us"],g,trace_frame=d["trace"])
                for k in ("interpolated","traced","reused"):
                    self.fixed_counts[k] += r[k]
            if "end" in self.shots and len(self.end_intervals)<12:
                self.end_intervals.append(dict(game_frame=g,us=r["us"],gpu_us=d["gpu_us"],
                                               cpu_us=d["cpu_us"],wait_us=d["wait_us"]))
        self.last_shown_game = g

    def consume(self, line, index):
        tag = line.partition(" ")[0][1:-1]
        if tag in TAGS:
            self.renderer.push(tag,fields(line),index,self.draw)
            return
        if tag == "p5-logic":
            r = fields(line)
            self.events["logic_updates"] += 1
            match(r,seq=self.events["logic_updates"])
            (self.logic if r["seq"]>=self.start else self.boot_logic).add(r["us"],r["seq"])
            if self.present.first is not None and self.present.first<=r["us"]<self.present.first+180_000_000:
                self.fixed_logic.add(r["us"],r["seq"])
        elif tag == "p5-present":
            self.shown(fields(line))
        elif tag == "p4-raster":
            self.raster(fields(line))
        elif line.startswith("[input] scripted "):
            self.events["scripted_receipts"] += 1
            if line == "[input] scripted stick at 0,0 from frame 4440":
                self.events["cove_stick_reset"] += 1
            frame = re.search(r" frame (\d+)$",line)
            require(frame, "invalid scripted input receipt")
            n = int(frame[1])
            if n>=START:
                require(line == f"[input] scripted press at frame {n}" and
                        len(self.presses)<len(PRESSES) and n==PRESSES[len(self.presses)],
                        f"missing or unexpected scripted input at {n}")
                self.presses.append(n)
        elif line.startswith("ctl: reading commands from "):
            require(re.fullmatch(r"ctl: reading commands from .+control\.txt \(process \d+\)",line),
                    "unexpected command source")
            self.events["ctl"] += 1
        elif line.startswith("ctl:"):
            written = re.fullmatch(r"ctl: shot (scene|end)\.png written, frame (\d+)",line)
            if written:
                shot = self.shots[written[1]]
                require("written" not in shot and int(written[2])>=shot["frame"],"invalid screenshot write")
                if written[1]=="scene":
                    require(int(written[2])<self.start,"screenshot inside clean timing window")
                shot["written"] = int(written[2])
                return
            shot = re.fullmatch(r"ctl: shot (scene|end)\.png asked for at frame (\d+)",line)
            require(shot and shot[1] not in self.shots, f"unexpected control input: {line}")
            kind, game = shot[1],int(shot[2])
            if kind=="end":
                require("scene" in self.shots and self.present.span>=180_000_000,
                        "end screenshot would affect the first 180 seconds")
            else:
                require(0<self.chosen<game<self.start and self.last_shown_game<self.start,
                        "initial screenshot outside the entry interval")
            self.shots[kind] = dict(frame=game, previous_present_us=(self.present.last or self.boot.last))
        elif tag == "warp":
            if line == f"[warp] asked for {STAGES[self.opts['route']]} at frame 2620":
                self.events["warp"] += 1
            else:
                choice = re.fullmatch(r"\[warp\] scenario 1 chosen (\d+) frames after",line)
                require(choice and self.events["warp"]==1 and not self.chosen, f"invalid warp {line}")
                self.chosen = 2620+int(choice[1])
        elif tag == "p41-queue":
            q = fields(line)
            role = q["worker"]
            require(role not in self.queues and role in (0,1) and q["flags"]&7 == 4,"wrong transfer queue")
            match(q,pci=self.renderer.devices[role][0],graphics=0,transfer=1,calibrated=1,
                  granularity="1,1,1",queue_index=0,requested=2)
            self.queues[role] = q
        elif tag == "p2-device":
            r = fields(line)
            require(r["worker"] in ("true","false"),"bad physical GPU role")
            role = int(r["worker"]=="true")
            pci, uuid = self.renderer.devices[role]
            match(r,pci=pci,uuid=uuid,family=0,mirror="true")
            require(role not in self.devices and r["luid"] not in self.devices.values(),"duplicate physical device")
            self.devices[role] = r["luid"]
        elif tag == "p41-image":
            r = fields(line)
            match(r,width=3840,graphics=0,transfer=1,sharing="concurrent",format="rgba16f",
                  layout="general",pci=self.renderer.devices[r["worker"]][0])
            self.images.add((r["worker"],r["name"]))
        elif tag == "p3-detach":
            r = fields(line)
            require(r["role"] in ("primary","worker") and r["role"] not in self.detached,"duplicate detach")
            match(r,reason="normal",drained="true",pci=self.renderer.devices[int(r["role"]=="worker")][0])
            self.detached.add(r["role"])
        elif tag == "p5-clock":
            match(fields(line),nominal_hz=60,interpolate=1,fg=0)
            self.events["clock"] += 1
        elif line.startswith("[p2-mirror] complete "):
            require(self.wrap is None, "duplicate mirror summary")
            self.wrap = fields(line.replace(" complete "," ",1))
        elif tag == "pace":
            self.events["pacing_switches"] += 1
            if "one picture of a game frame is all the card has time for" in line:
                self.events["pacing_limited"] += 1
            if len(self.pace)<24:
                self.pace.append(dict(game_frame=self.last_game,message=line))
        elif line.startswith("[render] Vulkan on "):
            require("internal resolution 3840x2160, 1x MSAA" in line,"not native 4K rendering")
            self.events["renderer"] += 1
        elif line.startswith("[closing] the graphics card is idle:"):
            self.events["idle"] += 1
        elif line.startswith("[closing] the save is whole on disk:"):
            self.events["saved"] += 1
        elif line == "stopping after the requested time":
            self.events["timeout"] += 1
        elif tag in ("p5-fg","p5-dlss","p62-readback","p2-readback","crash") or tag.endswith("-error") or any(
                s in line for s in ("path tracing is off","panicked at","ERROR_DEVICE_LOST")):
            raise ValueError(f"unexpected event at line {index}: {line[:160]}")

    def finish(self, report):
        self.renderer.finish()
        require(self.draw and self.draw["handled"]==self.draw["shown"] and next(self.frames,None) is None,
                "incomplete frame CSV or presentation tail")
        # A logic update can be enqueued just as the timed shutdown starts.
        tail = next(self.games,None)
        if tail:
            require(int(tail["game_frame"]) == self.last_game+1 and next(self.games,None) is None,
                    "unaccounted logic CSV tail")
        require(0<=self.events["logic_updates"]-self.last_game<=4, "logic/presentation tail divergence")
        require(set(self.devices)==set(self.queues)=={0,1} and self.detached=={"primary","worker"}
                and self.images=={(r,n) for r in (0,1) for n in ("around","specular","direct")},
                "missing devices, queues, shared targets or normal teardown")
        match(self.events,clock=1,renderer=2,idle=2,saved=1,timeout=1)
        require(self.wrap is not None, "missing mirror completion")
        match(self.wrap,draws=self.events["draws"],traces=self.renderer.complete)
        match(report, plans=self.renderer.complete,early_samples=2*self.renderer.complete)
        match(report["actual"], **{k:self.events[k] for k in ("logic_updates","presented","traced","reused","interpolated")})
        require(report["window"]["frame_log_rows"]==self.events["draws"],"frame log count changed")

    def summary(self):
        require(self.events["warp"]==1 and 2620<=self.chosen<self.start and self.events["cuts_after_warp"]>0,
                "no validated scenario selection followed by a cut")
        require(self.at["traced"]>1 and self.at["feedback"] and self.logic.span>0 and
                (self.at["interpolated"] or (self.events["pacing_limited"] and self.events["interpolated"] and
                 self.at["traced"]==self.present.count)),
                "no post-entry path tracing, scheduling, logic or interpolation evidence")
        due = [n for n in PRESSES if n<=self.last_game]
        require(self.presses[:len(due)]==due and self.events["cove_stick_reset"]==int(self.opts["route"]=="cove"),
                "missing soak input acknowledgement")
        span = self.present.span
        longest = max(self.fresh.gaps.high,self.fresh.first-self.present.first,self.present.last-self.fresh.last)
        counts = dict(self.at,interpolation_observed=bool(self.at["interpolated"]), longest_consecutive_light_reuses=self.longest_reuse,
                      longest_without_shown_fresh_trace_us=longest,
                      fresh_present_fraction=round(self.at["traced"]/self.present.count,6),
                      transferred_gb_per_second=round(self.at["transfer_bytes"]/span/1000,5))
        return dict(start_game_frame=self.start, last_presented_game_frame=self.last_shown_game,
                    duration_seconds=span/1e6, full_run=dict(self.events, completed_traces=self.renderer.complete),
                    stage_window=counts,logic=self.logic.result(),present=self.present.result(),
                    traced_present=self.fresh.result(),split_percent_histogram=dict(self.sharing),
                    first_180_seconds=dict(complete=self.present.span>=180_000_000,
                        logic=self.fixed_logic.result(),present=self.fixed_present.result(),
                        traced_present=self.fixed_fresh.result(),counts=dict(self.fixed_counts),
                        trace_timings_us={k:h.result() for k,h in self.fixed_hist.items()}),
                    end_shot_following_presents=self.end_intervals,
                    startup_and_warp=dict(present=self.boot.result(),logic=self.boot_logic.result()),
                    pacing_events_first24=self.pace, cuts_after_selection_first24=self.cuts,
                    timings_us={k:h.result() for k,h in self.hist.items()},
                    slowest_traces=[row for _,_,row in sorted(self.slowest,reverse=True)],
                    queue_families=self.queues,device_luids=self.devices,
                    log_warp_selected_at=self.chosen,
                    scripted_input=dict(planned_a_presses=len(PRESSES), due_through_last_render=len(due),
                        confirmed_presses=len(self.presses), confirmed_frames=self.presses,
                        stick_reset_receipts=self.events["cove_stick_reset"],
                        all_receipts=self.events["scripted_receipts"],
                        note="Button A is verified in the command. The engine acknowledges each press by frame."),
                    severe_gaps=dict(logic=self.logic.gaps.high>=1e6, present=self.present.gaps.high>=1e6,
                                     no_fresh_trace=longest>=1e6))


def replay(folder, opts, report, start=START):
    with (folder/"frames.csv").open("r",newline="",encoding="utf-8-sig") as frames, \
            (folder/"frames.csv.game.csv").open("r",newline="",encoding="utf-8-sig") as games, \
            (folder/"game.log").open("r",encoding="utf-8",errors="replace") as log:
        live = Live(opts,csv.DictReader(frames),csv.DictReader(games),start)
        for i,line in enumerate(log,1):
            try:
                live.consume(line.rstrip("\r\n"),i)
            except (ValueError,TypeError,KeyError,IndexError) as error:
                raise ValueError(f"game.log line {i}: {error}") from error
        live.finish(report)
        return live


def evaluate(name, min_seconds=180):
    folder = (RUNS/name).resolve()
    require(folder.parent==RUNS.resolve() and folder.name==name, "invalid run ID")
    signature = {n: (folder/n).stat().st_mtime_ns for n in FILES}
    plan,report = read(folder/"plan.json"),read(folder/"report.json")
    opts = check_launch(folder,plan,report)
    live = replay(folder,opts,report)
    stats = live.summary()
    hashes = {n:digest(folder/n) for n in FILES}
    require(signature=={n:(folder/n).stat().st_mtime_ns for n in FILES},"input changed during replay")
    require(live.events["ctl"]==1 and "scene" in live.shots and
            all("written" in info for info in live.shots.values()),"missing screenshot request or write evidence")
    scene = check_scene(folder,opts["route"],plan["exe_sha256"],hashes["game.log"],live.chosen,live.shots)
    reasons = []
    if not scene["confirmed"]:
        reasons.append(scene["reason"])
    elif "end" in live.shots and not scene["end_confirmed"]:
        reasons.append("end screenshot awaits scene confirmation")
    if stats["duration_seconds"]<min_seconds:
        reasons.append("insufficient measured post-entry duration")
    if any(stats["severe_gaps"].values()):
        reasons.append("one-second interruption in stage window")
    return dict(schema="faceship.p65.stability.v1",run=name,route=opts["route"],passed=not reasons,
                reasons=reasons, required_seconds=min_seconds, scene=scene,sha256=hashes,
                executable=plan["exe_sha256"],statistics=stats,
                measurement="Presentation times come from the renderer. Nearest-rank quantiles use 10 us bins below 100 ms and 1 ms bins above. The full window includes end screenshot overhead if requested. First 180 s exclude both screenshot requests.")


def save(path, result):
    text = json.dumps(result,indent=2,allow_nan=False,ensure_ascii=False)+"\n"
    if path.exists():
        require(read(path)==json.loads(text),f"previous report differs: {path}")
    else:
        path.parent.mkdir(parents=True,exist_ok=True)
        with path.open("x", encoding="utf-8") as file:
            file.write(text)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--out",type=Path)
    parser.add_argument("--min-seconds",type=float,default=180)
    parser.add_argument("--diagnostic",action="store_true",help="read-only analysis; no acceptance")
    args = parser.parse_args(argv)
    require(math.isfinite(args.min_seconds) and args.min_seconds>=0,"invalid minimum duration")
    results = []
    for name in args.ids:
        result = evaluate(name,args.min_seconds)
        stats = result["statistics"]
        print(name, "diagnostic" if args.diagnostic else "PASS" if result["passed"] else "FAIL",
              "duration", stats["duration_seconds"],"logic Hz",stats["logic"]["hz"],
              "presentation Hz",stats["present"]["hz"],"fresh trace Hz",stats["traced_present"]["hz"],
              "present p99 us",stats["present"]["interval_us"]["p99"],"reasons",result["reasons"])
        if not args.diagnostic and result["scene"]["confirmed"] and result["scene"].get("end_confirmed",True):
            save(RUNS/name/"stability.json",result)
        results.append(result)
    if args.out and not args.diagnostic:
        save(args.out,dict(passed=all(r["passed"] for r in results),runs=results))
    return 0 if all(r["passed"] for r in results) or args.diagnostic else 1


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError,ValueError,KeyError,IndexError,TypeError,OverflowError) as e:
        sys.exit(f"FAIL: {e}")
