"""FaceShip P5 live gameplay and scripted tests. DLSS and FG require actual runtime evidence."""
import argparse
import datetime
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from build import BUILD, EXE, ROOT, P2, digest


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


recipe = module("p2recipe", P2 / "accept.py")
baseline = recipe.baseline
transport = module("transport", ROOT / "tools/validation/transport.py")
probe = ROOT / "build/p1-async/release/vk-transfer.exe"
ROUTES = recipe.ROUTES
SIZES = {1280:720, 1920:1080, 2560:1440, 3840:2160}
RATIOS = {"quality":1.5, "balanced":1.7, "performance":2.0}
DEFAULT_PROFILE = dict(mode="mgpu", split=56, adaptive=1, paths=4, bounces=4)


def profile_path():
    return ROOT/"runs/p5-play-data/mgpu.txt"


def read_profile():
    path = profile_path()
    if not path.exists():
        return DEFAULT_PROFILE.copy()
    fields = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in DEFAULT_PROFILE or key in fields:
            raise ValueError(f"{path}: expected exactly one key=value line per P5 option")
        if key=="mode":
            if value not in ("single","mgpu"):
                raise ValueError(f"{path}: mode must be single or mgpu")
            fields[key] = value
        else:
            low,high = {"split":(1,99),"adaptive":(0,1),"paths":(1,8),"bounces":(1,8)}[key]
            if not re.fullmatch(r"[0-9]{1,2}",value) or not low<=int(value)<=high:
                raise ValueError(f"{path}: {key} must be {low}..{high}")
            fields[key] = int(value)
    if fields.keys() != DEFAULT_PROFILE.keys():
        raise ValueError(f"{path}: incomplete P5 profile")
    return fields


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("id", nargs="?", help="unique run ID, defaults to timestamp")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--single", action="store_true", help="one GPU (default)")
    group.add_argument("--mgpu", action="store_true", help="prefer dual, allow startup fallback")
    group.add_argument("--require-dual", action="store_true", help="reject startup fallback")
    p.add_argument("--route", choices=["play", *ROUTES], default="play")
    p.add_argument("--profile",action="store_true",help="load runs/p5-play-data/mgpu.txt for play only")
    p.add_argument("--width", type=int, choices=SIZES, help="native internal width or DLSS output width")
    p.add_argument("--height", type=int, choices=SIZES.values(), help="matching 16:9 height")
    p.add_argument("--borderless", action="store_true", help="use primary monitor size instead of a decorated window")
    p.add_argument("--foreground", action="store_true", help="scripted run without --background")
    p.add_argument("--upscale", choices=["off","dlss","rr"], default="off")
    p.add_argument("--dlss-debug", action="store_true", help="enable Streamline diagnostic logging")
    p.add_argument("--quality", choices=RATIOS, default="quality")
    p.add_argument("--fg", type=int, choices=[0,2,3,4], default=0, help="DLSS-G multiplier, 0 disables")
    p.add_argument("--native-hz", type=int, help="optional interpolation budget 61..1000 Hz, without FG")
    p.add_argument("--rate", type=int, choices=[1,2], default=1)
    p.add_argument("--paths", type=int, choices=range(1,9))
    p.add_argument("--bounces", type=int, choices=range(1,9),
                   help="maximum diffuse path length for this process only")
    p.add_argument("--adaptive", action=argparse.BooleanOptionalAction, help="enable feedback-based dual row assignment")
    p.add_argument("--local-worker", action=argparse.BooleanOptionalAction, help="limit the worker's first-hit work to its rows")
    p.add_argument("--seconds", type=int, default=90)
    p.add_argument("--split", type=int, help="percent of upper rows, 0 == one full dispatch (single only)")
    p.add_argument("--interpolate", action="store_true", help="enable interpolation on scripted runs")
    p.add_argument("--transfer", choices=("serial","primary","both"), default="both",
                   help="transfer mode when running two devices")
    p.add_argument("--reverse", action="store_true", help="swap primary and worker PCI addresses")
    p.add_argument("--flip", action="store_true", help="give worker upper rows")
    check = p.add_mutually_exclusive_group()
    check.add_argument("--frames", type=int, nargs="+", help="read back merged and reference raw textures")
    check.add_argument("--images", action="store_true", help="seven screenshots for the Sky Station route")
    check.add_argument("--fail-probe", action="store_true", help="simulate an unavailable worker")
    check.add_argument("--stale", type=int, help="deliberately mismatch one trace serial")
    a = p.parse_args(argv)
    if not a.id:
        a.id = datetime.datetime.now().strftime("p5-%Y%m%d-%H%M%S-%f")
    if a.width is None:
        default = 3840 if a.profile and a.route=="play" and a.upscale=="off" else 1920
        a.width = next((w for w,h in SIZES.items() if h == a.height),default)
    a.height = a.height or SIZES[a.width]
    if SIZES[a.width] != a.height:
        p.error("--width and --height must select a matching 16:9 mode")
    if a.fg and a.upscale == "off":
        p.error("--fg requires --upscale dlss or rr")
    if a.upscale == "rr" and a.rate != 1:
        p.error("Ray Reconstruction requires --rate 1")
    if a.fg and a.interpolate:
        p.error("DLSS-G replaces frame interpolation")
    if a.native_hz is not None and (a.fg or not 61 <= a.native_hz <= 1000 or
                                    (a.route != "play" and not a.interpolate)):
        p.error("--native-hz requires interpolation, --fg 0 and a value in 61..1000")
    a.profile = a.profile and a.route == "play"
    prefs = read_profile() if a.profile else {}
    if a.profile:
        # A single-card session can still remember the user's next dual run.
        a.pref_split = a.split or prefs["split"]
        a.pref_adaptive = int(a.adaptive) if a.adaptive is not None else prefs["adaptive"]
    if a.profile and not (a.single or a.mgpu or a.require_dual):
        a.single = prefs["mode"]=="single"
        a.mgpu = not a.single
    a.dual = a.mgpu or a.require_dual
    if a.paths is None:
        a.paths = prefs.get("paths",1)
    if a.bounces is None:
        a.bounces = prefs.get("bounces",4)
    if a.adaptive is None:
        a.adaptive = a.dual and bool(prefs.get("adaptive",0))
    if a.local_worker is None:
        a.local_worker = a.dual and a.route=="play"
    if a.split is None:
        a.split = prefs.get("split",50) if a.dual else 0
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}", a.id):
        p.error("invalid run ID")
    if not (0 <= a.split <= 99) or a.dual and not a.split or a.seconds < 1:
        p.error("dual needs --split 1..99, seconds must be positive")
    if not a.dual and (a.reverse or a.flip or a.fail_probe or a.stale is not None or a.adaptive or a.local_worker):
        p.error("dual-only option")
    if a.stale is not None and (a.stale < 1 or not a.require_dual):
        p.error("--stale needs a positive trace number and --require-dual")
    if a.frames and (min(a.frames) < 1 or a.split == 0):
        p.error("invalid frame or missing split")
    if a.route == "play" and (a.frames or a.images or a.stale is not None):
        p.error("readback and runtime injection only supported on scripted runs")
    if a.images and a.route != "sky":
        p.error("--images requires --route sky")
    return a


def preflight(a, out):
    if a.fail_probe:
        raise ValueError("injected worker probe failure")
    directed = ("01:00.0", "03:00.0") if a.reverse else ("03:00.0","01:00.0")
    # Preflight uses the requested render extent. Actual active rows are verified separately.
    width,height = input_size(a, a.width, a.height)
    case = dict(src=directed[0], dst=directed[1], width=width, height=height,
                rate=a.rate, frames=5, warmup=1, mode="import", segments=4, delay_ms=0, verify=True)
    transport.invoke(out,"devices",probe,["--list"],30)
    inv = transport.inventory(transport.read_result(out,"devices",["--list"]),True)
    args = transport.cli(case)
    transport.invoke(out,"probe",probe,args,30)
    raw = transport.read_result(out,"probe",args)
    return dict(binary=digest(probe),devices=inv,verify=transport.validate(raw,case,inv))


def input_size(a, width, height):
    ratio = RATIOS[a.quality] if a.upscale != "off" else 1.0
    return tuple(math.ceil(n/ratio-0.01) for n in (width,height))


def check_kit(a):
    if a.upscale == "off":
        return {}
    folder = EXE.parent/"hd/kits/dlss"
    files = ["kit.txt","sl.interposer.dll","sl.common.dll","sl.dlss.dll","nvngx_dlss.dll"]
    if a.upscale == "rr":
        files.extend(["sl.dlss_d.dll","nvngx_dlssd.dll"])
    if a.fg:
        files.extend(["sl.dlss_g.dll","nvngx_dlssg.dll","sl.reflex.dll","sl.pcl.dll"])
    missing = [f for f in files if not (folder/f).is_file() or not (folder/f).stat().st_size]
    if missing:
        raise ValueError(f"DLSS dependencies missing from {folder}: {', '.join(missing)}. "
                         "For native rendering use --upscale off --fg 0.")
    return {f:digest(folder/f) for f in files}


def settings(a):
    # Native paths can supersample into a smaller window. A DLSS kit instead
    # chooses its input from the real output extent and the quality ratio.
    internal = f"{a.height}p" if a.upscale == "off" else "auto"
    return f"""version = 6
[play]
discord_status = false
[display]
window_mode = "{'borderless' if a.borderless else 'windowed'}"
width = {a.width}
height = {a.height}
hdr = false
[graphics]
gpu = "{baseline.GPU}"
path_tracing = true
path_tracing_bounces = {min(a.bounces,4)}
ray_reconstruction = {str(a.upscale == "rr").lower()}
upscaler = "{'off' if a.upscale == 'off' else 'dlss'}"
upscale_quality = "{a.quality}"
frame_generation = "{'dlss' if a.fg else 'off'}"
reflex = "{'on' if a.fg else 'off'}"
frame_interpolation = {str(not a.fg and (a.interpolate or a.route == "play")).lower()}
internal_resolution = "{internal}"
internal_scale = 1.0
framerate_cap = "uncapped"
vsync = "off"
msaa = 1
hd_textures = false
"""


def window_args(cmd,a):
    cmd = cmd.copy()
    if a.foreground and "--background" in cmd:
        cmd.remove("--background")
    if "--window" in cmd:
        start = cmd.index("--window")
        del cmd[start:start+2]
    if not a.borderless:
        width = min(a.width,1920) if a.upscale=="off" else a.width
        cmd += ["--window", f"{width}x{SIZES[width]}"]
    if "--aspect" not in cmd:
        cmd += ["--aspect", "16:9"]
    return cmd


def check_budget(log, a, dual):
    lines = [line for line in log.splitlines() if line.startswith("[p45-budget]")]
    cards = ["01:00.0", "03:00.0"]
    if dual and a.reverse:
        cards.reverse()
    roles = set()
    for line in lines:
        fields = dict(item.split("=",1) for item in line.split()[1:])
        worker = int(fields["worker"])
        if (worker not in (0,1) or worker > int(dual)
                or (dual and fields["pci"] != cards[worker])
                or [int(fields[key]) for key in ("paths","bounces","rate")] != [a.paths,a.bounces,a.rate]
                or int(fields["trace_frame"]) < 1):
            raise ValueError(f"unexpected tracing budget: {line}")
        roles.add(worker)
    if roles != ({0,1} if dual else {0}):
        raise ValueError("missing device budget evidence")
    return dict(paths=a.paths, bounces=a.bounces, rate=a.rate, workers=sorted(roles))


def events(log,tag):
    return [dict(s.split("=",1) for s in line.split()[1:] if "=" in s)
            for line in log.splitlines() if line.startswith(f"[p5-{tag}] ")]


def verify_runtime(log,a,result):
    def need(ok,message):
        if not ok:
            raise ValueError(f"P5: {message}. See game.log")

    def rate(rows,check_sequence=True):
        if len(rows)<2:
            return None
        times = [int(r["us"]) for r in rows]
        need((not check_sequence or all(int(r["seq"])==i for i,r in enumerate(rows,1))) and times[-1]>times[0]
             and times==sorted(times),"invalid event sequence or clock")
        return (len(rows)-1)*1e6/(times[-1]-times[0])

    clocks = events(log,"clock")
    logic = events(log,"logic")
    shown = events(log,"present")
    dlss = events(log,"dlss")
    kits = events(log,"kit")
    fg = events(log,"fg")
    armed = [s for s in shown if s["armed"]=="1"]
    valid = [s for s in armed if s["status"]=="0"]
    total = sum(int(s["reported"]) for s in valid)
    modes = sorted({s["actual"] for s in dlss})
    dims = sorted({tuple(int(s[k]) for k in ("input_width","input_height","output_width","output_height"))
                   for s in dlss})
    real = [s for s in dlss if s["traced"]=="1"]
    actual = dict(kits=kits, clocks=clocks, logic_updates=len(logic), logic_hz=rate(logic),
                  presented=len(shown), present_hz=rate(shown), traced=sum(int(s["traced"]) for s in shown),
                  reused=sum(int(s["reused"]) for s in shown), interpolated=sum(int(s["interpolated"]) for s in shown),
                  dlss_modes=modes, dlss_calls=len(dlss), dlss_traced=len(real), dimensions=dims,
                  fg_config=fg, fg_armed=len(armed), fg_status_ok=len(valid), fg_reported=total,
                  fg_reported_per_valid=total/len(valid) if valid else None)
    result["actual"] = actual
    # Interactive play does not enable the 240-frame debug timer. The successful
    # presentation hook records whether that exact draw had a fresh Tracer::record.
    result["pt_observed"] = actual["traced"] > 0
    # A common recent host-time interval avoids mixing cold shader compilation
    # into gameplay rates. Keep whole-process counters alongside it.
    if len(logic)>1 and len(shown)>1:
        end = min(int(logic[-1]["us"]),int(shown[-1]["us"]))
        start = max(int(logic[0]["us"]),int(shown[0]["us"]),end-3_000_000)
        recent_logic,recent_shown = ([e for e in rows if start<=int(e["us"])<=end] for rows in (logic,shown))
        if end>start and min(len(recent_logic),len(recent_shown))>=2:
            actual["recent"] = dict(start_us=start,end_us=end,logic_hz=rate(recent_logic,False),
                                    present_hz=rate(recent_shown,False),logic_updates=len(recent_logic),
                                    presented=len(recent_shown))
    need(len(result["vulkan"])==1+int(result["dual"]) and not result["pt_errors"],"Vulkan/PT evidence missing")
    need(all(r["gpu"]==baseline.GPU and r["msaa"]==1 for r in result["vulkan"]),"wrong device or MSAA")
    need(clocks and all(int(c["nominal_hz"])==60 for c in clocks) and logic and shown,"missing 60 Hz clock, logic or presentation log")
    need(result["pt_observed"],"no actual presented path-traced draw")
    need(all(c["interpolate"]==str(int(not a.fg and (a.route=="play" or a.interpolate))) for c in clocks),
         "interpolation configuration mismatch")
    if a.native_hz:
        need(all(int(c["budget_hz"])==a.native_hz for c in clocks),"native interpolation budget mismatch")
    need(len(kits)==len(result["vulkan"]) and {k["worker"] for k in kits}==({"0","1"} if result["dual"] else {"0"}),
         "missing device kit status")
    if a.upscale=="off":
        need(not dlss and not any(k["backend"]=="dlss" for k in kits),"unexpected DLSS")
        need(all((v["width"],v["height"])==(a.width,a.height) for v in result["vulkan"]),"native internal size mismatch")
    else:
        wanted = "rr" if a.upscale=="rr" else "sr"
        need(any(k["worker"]=="0" and k["backend"]=="dlss" and k["requested"]==wanted for k in kits),
             "no DLSS kit on primary")
        need(all(k["backend"]=="off" for k in kits if k["worker"]=="1"),"worker enabled upscaler")
        primary = next(k["pci"] for k in kits if k["worker"]=="0")
        need(real and all(s["worker"]=="0" and s["pci"]==primary and s["requested"]==wanted for s in dlss)
             and all(s["actual"]==wanted for s in real),"requested upscaler did not run on primary traced frames")
        if wanted=="rr":
            need(all(s["guides"]=="1" for s in real),"RR used no real guides")
        for iw,ih,ow,oh in dims:
            need(min(iw,ih,ow,oh)>0 and all(abs(x-y)<=2 for x,y in zip((iw,ih),input_size(a,ow,oh))),
                 "input/output ratio differs from quality mode")
    if a.fg:
        need("[p5-fg-error]" not in log and fg and all(int(x["configured"])==int(x["requested"])==a.fg
             and int(x["max_generated"])>=a.fg-1 for x in fg),"FG unsupported or incorrectly configured")
        if valid and len(valid)==len(armed) and all(int(x["reported"])==1 for x in valid):
            raise ValueError(f"DLSS-G 请求 {a.fg}×，{len(valid)} 次状态均为 0，但每次只报告 1 幅画面。"
                             "没有检测到额外生成帧，本次 FG 未通过。建议关闭 FG，使用 --fg 0。")
        need(valid and all(x["fg"]=="1" for x in armed) and any(int(x["reported"])>=2 for x in valid),
             "no generated pictures reported")
        actual["fg_peak_reported"] = max(int(x["reported"]) for x in valid)
        actual["fg_requested"] = a.fg
    else:
        need(not armed and not fg and all(s["fg"]=="0" and s["reported"]=="0" for s in shown),"unexpected FG activity")


def launch(a):
    manifest = json.loads((BUILD/"manifest.json").read_text())
    if digest(EXE) != manifest["exe"]:
        raise ValueError("P5 executable mismatch")
    disc = ROOT/"inputs/DATA"
    info = baseline.check_disc(disc)
    if info["dol_sha256"] != "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281":
        raise ValueError("game input mismatch")
    out = ROOT/"runs"/a.id
    out.mkdir(exist_ok=False)
    print(f"P5 run: {out}",flush=True)
    play = a.route == "play"
    nand = ROOT/"runs/p5-play-data/nand" if play else out/"nand"
    nand.mkdir(parents=True, exist_ok=play)
    config = settings(a)
    (out/"settings.toml").write_text(config, encoding="utf-8")
    argv = [a.id,"--disc",str(disc),"--game",str(EXE),"--width",str(min(a.width,1920)),
            "--seconds",str(a.seconds),"--rate",str(a.rate)]
    if play:
        width = min(a.width,1920)
        cmd = [str(EXE),"--disc",str(disc),"--nand",str(nand),"--settings",str(out/"settings.toml"),
               "--window",f"{width}x{width*9//16}","--aspect","16:9","--no-mods","--overlay","off"]
        flags = {"SB4_PT_DENOISE":"1","SB4_PT_PATHS":str(a.paths),"SB4_PT_RATE":str(a.rate)}
    else:
        argv.extend(["--mode", "capture" if a.images else "timing"])
        if a.route != "title":
            argv += ["--new-file","--stage-anywhere",*ROUTES[a.route]]
        if a.images:
            argv += ["--dump-from","3240","--dump-every","180","--dump-to","4320"]
            (out/"images").mkdir()
        script = baseline.parse_args(argv)
        # The unchanged P0 parser accepts only 1..4. Forward the already validated
        # P4 Next value to the same route builder without persisting an invalid menu setting.
        script.paths = a.paths
        cmd, flags = baseline.launch_args(script,out)
    cmd = window_args(cmd,a)
    flags.update(SB4_P4_BOUNCES=str(a.bounces), SB4_P5_FG=str(a.fg), SB4_P5_LOG="1")
    if a.native_hz:
        flags["SB4_P5_NATIVE_HZ"] = str(a.native_hz)
    if a.dlss_debug:
        flags["SB4_P5_DLSS_DEBUG"] = "1"
    if a.profile:
        flags.update(SB4_P5_PROFILE=str(profile_path().absolute()), SB4_P5_PREF_MODE="mgpu" if a.dual else "single",
                     SB4_P5_PREF_SPLIT=str(a.pref_split), SB4_P5_PREF_ADAPTIVE=str(a.pref_adaptive))
    result = dict(mode="play" if play else "capture" if a.images else "timing", passed=False,
                  requested=vars(a), dual=a.dual, fallback=None)
    try:
        result["kit"] = check_kit(a)
        if a.dual:
            try:
                result["probe"] = preflight(a,out)
            except (OSError,ValueError,TypeError,KeyError) as e:
                result["fallback"] = str(e)
                if a.require_dual:
                    raise ValueError(f"strict preflight failed: {e}") from e
                result["dual"] = False
                print("Worker preflight failed, starting single:",e,flush=True)
        if result["dual"]:
            flags.update(SB4_P2_MIRROR="1",SB4_P3="1",SB4_P41_MODE=a.transfer)
            if a.adaptive:
                flags["SB4_ADAPTIVE"]="1"
            if a.local_worker:
                flags["SB4_LOCAL_WORKER"]="1"
            if a.reverse:
                flags["SB4_P3_REVERSE"]="1"
            if a.flip:
                flags["SB4_P3_FLIP"]="1"
            if a.stale:
                flags["SB4_P3_INJECT_STALE"]=str(a.stale)
        flags["SB4_P2_SPLIT"]=str(a.split)
        if a.frames:
            flags["SB4_P2_FRAMES"]=",".join(map(str,sorted(set(a.frames))))
            if shutil.disk_usage(out).free < 4_000_000_000 + a.width**2*64*len(a.frames):
                raise OSError("insufficient free disk for readbacks")
        def execute():
            env = {k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
            env.update(flags)
            baseline.save(out/"plan.json",dict(options=vars(a),command=cmd,env=flags,input=info,settings=config,
                          build=manifest,exe_sha256=manifest["exe"],dual=result["dual"],fallback=result["fallback"],
                          kit=result["kit"]))
            with (out/"game.log").open("xb") as stream:
                proc=subprocess.run(cmd,cwd=out,env=env,stdout=stream,stderr=subprocess.STDOUT,
                                    timeout=None if play else a.seconds+65, check=False)
            result["exit_code"]=proc.returncode
            return (out/"game.log").read_text(encoding="utf-8",errors="replace")
        log=execute()
        if (a.mgpu and result["dual"] and "[p3-ready]" not in log and "first picture handed" not in log
                and result["exit_code"] not in (0,2)):
            result["fallback"]=f"dual initialization failed, exit {result['exit_code']}"
            result["dual"]=False
            for name in ("game.log","plan.json"):
                (out/name).rename(out/("init-"+name))
            for k in list(flags):
                if k.startswith(("SB4_P3","SB4_P41")) or k in ("SB4_P2_MIRROR","SB4_ADAPTIVE","SB4_LOCAL_WORKER"):
                    del flags[k]
            print("Dual initialization failed, starting single",flush=True)
            log=execute()
        if digest(EXE)!=manifest["exe"]:
            raise ValueError("program changed during run")
        if a.stale or any(tag in log for tag in ("[p41-error]", "[p3-error]", "[crash]", "[p2-error]",
                "[p4-error]", "[p45-error]", "[adaptive-error]", "[local-error]", "path tracing is off")):
            raise ValueError("injection test or render failure, see game.log")
        if result["dual"] and ("[p3-ready]" not in log or "[p3-bridge]" not in log or "[p41-dma]" not in log):
            raise ValueError("missing live dual bridge evidence")
        result["budget"] = check_budget(log,a,result["dual"])
        result.update(baseline.trace_report(log))
        verify_runtime(log, a, result)
        if play:
            if result["exit_code"]!=0:
                raise ValueError("unexpected game exit")
        else:
            baseline.verify_stop(result["exit_code"],log)
            result["warp"]=baseline.warp_report(log,script.stage)
            if script.stage and (not any(w["stage"]==script.stage.split(":")[0] for w in result["warp"]["issued"])
                                 or not any(w["scenario"]==1 for w in result["warp"]["selected"])):
                raise ValueError("target stage not selected")
            if a.images:
                result["image_sha256"]={p.name:digest(p) for p in (out/"images").glob("*.png")}
                if set(result["image_sha256"])!={f"frame-{f:06d}.png" for f in range(3240,4321,180)}:
                    raise ValueError("missing images")
            else:
                result["window"]=baseline.summarize_rows(out/"frames.csv",0)
        result["passed"]=True
    except Exception as e:
        result["error"]=str(e)
        raise
    finally:
        baseline.save(out/"report.json",result)
    print(out/"report.json")


if __name__=="__main__":
    try:
        launch(parse(sys.argv[1:]))
    except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as e:
        sys.exit(f"FAIL: {e}")
