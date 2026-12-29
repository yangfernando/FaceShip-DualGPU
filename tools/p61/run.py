"""P6.1 full-density scene reuse and safe worker pruning. Isolated play and scripted runs."""
import argparse
import datetime
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading


from build import BUILD, EXE, ROOT, P2, digest
import pace as policy


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


# Import P5 utilities with this script's own build.py. Neither its launcher
# nor its save directory is used. Cache and profile state stays isolated.
p5 = module("p61_common", ROOT/"tools/p5/run.py")
baseline, ROUTES, SIZES = p5.baseline, p5.ROUTES, p5.SIZES
preflight, settings, window_args = p5.preflight, p5.settings, p5.window_args
check_budget, verify_runtime = p5.check_budget, p5.verify_runtime
# P6.1 only. Prior saved profiles and explicit command line values win.
DEFAULT_PROFILE = dict(p5.DEFAULT_PROFILE,split=54,adaptive=1)
p5.DEFAULT_PROFILE = DEFAULT_PROFILE


def profile_path():
    return ROOT/"runs/p61-play-data/mgpu.txt"


p5.profile_path = profile_path
read_profile = p5.read_profile


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument("id", nargs="?", help="unique run ID, defaults to timestamp")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--single", action="store_true", help="one GPU (default)")
    group.add_argument("--mgpu", action="store_true", help="prefer dual, allow startup fallback")
    group.add_argument("--require-dual", action="store_true", help="reject startup fallback")
    p.add_argument("--route", choices=["play", *ROUTES], default="play")
    p.add_argument("--profile",action="store_true",help="load runs/p61-play-data/mgpu.txt for play only")
    p.add_argument("--width", type=int, choices=SIZES, help="native internal width")
    p.add_argument("--height", type=int, choices=SIZES.values(), help="matching 16:9 height")
    p.add_argument("--borderless", action="store_true", help="use primary monitor size instead of a decorated window")
    p.add_argument("--foreground", action="store_true", help="scripted run without --background")
    p.add_argument("--early",action=argparse.BooleanOptionalAction,help="send direct lighting before bounce segments")
    p.add_argument("--direct",action=argparse.BooleanOptionalAction,default=None,help="share direct lighting too (default for dual)")
    p.set_defaults(upscale="off",quality="quality",fg=0,dlss_debug=False)
    p.add_argument("--native-hz", type=int, help="optional interpolation budget 61..1000 Hz, with native rendering")
    p.add_argument("--rate", type=int, choices=[1,2], default=1)
    p.add_argument("--paths", type=int, choices=range(1,9))
    p.add_argument("--bounces", type=int, choices=range(1,9),
                   help="maximum diffuse path length for this process only")
    p.set_defaults(legacy=False)
    p.add_argument("--secondary",type=int,choices=[1,2,4,8,16,32],help="bounce sub-dispatches per device, preserving the four transfer packets")
    p.add_argument("--opaque",action=argparse.BooleanOptionalAction,default=None,help="specialize queries already restricted to opaque hits")
    p.add_argument("--pair",action=argparse.BooleanOptionalAction,default=None,help="nonblocking prefetch of motion pairing during single-picture pacing")
    p.add_argument("--scene",action=argparse.BooleanOptionalAction,help="reuse pure scene analysis inside a paired draw")
    p.add_argument("--raster",action=argparse.BooleanOptionalAction,help="prune unnecessary worker raster work")
    p.add_argument("--hybrid",action=argparse.BooleanOptionalAction,help="use DMA for all around pixels, compress only specular")
    p.add_argument("--compress",action=argparse.BooleanOptionalAction,help="lossless sparse bounce packets on the dual transfer path")
    p.add_argument("--balance",action=argparse.BooleanOptionalAction,help="fast split control (requires adaptive)")
    p.add_argument("--bands",action=argparse.BooleanOptionalAction,help="per-device adaptive direct bands")
    p.add_argument("--segments",type=int,choices=[1,2,4,8,16,32,64],help="fixed direct bands, or starting value with --bands")
    p.add_argument("--compact",action=argparse.BooleanOptionalAction,help="group remote shadow probes")
    p.add_argument("--pace",choices=["native","legacy"],default="native")
    p.add_argument("--soak",action="store_true",help="P6.5 scripted gameplay and telemetry")
    p.add_argument("--motion-audit",action="store_true",help="repeat soak inputs on an exact, non-interpolated capture")
    p.add_argument("--trial",action="store_true",help="short P6.5 scripted input without screenshots")
    p.add_argument("--adaptive", action=argparse.BooleanOptionalAction, help="enable feedback-based dual row assignment")
    p.add_argument("--local-worker", action=argparse.BooleanOptionalAction, help="limit the worker's first-hit work to its rows")
    p.add_argument("--seconds", type=int)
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
    if a.seconds is None:
        a.seconds=280 if a.soak else 130 if a.trial else 90
    if a.motion_audit and (not a.frames or a.interpolate or a.route in ("title","play") or not a.require_dual):
        p.error("--motion-audit needs --frames and --require-dual on a non-interpolated stage")
    if a.soak or a.trial:
        if (a.soak and a.trial) or a.route in ("title","play") or a.frames or a.images or not a.require_dual:
            p.error("select either soak or trial with --require-dual and a gameplay route, without captures")
        a.interpolate=True
        a.width=a.width or 3840
        a.paths=a.paths or 4
    if not a.id:
        a.id = datetime.datetime.now().strftime("p61-%Y%m%d-%H%M%S-%f")
    if a.width is None:
        default = 3840 if a.profile and a.route=="play" and a.upscale=="off" else 1920
        a.width = next((w for w,h in SIZES.items() if h == a.height),default)
    a.height = a.height or SIZES[a.width]
    if SIZES[a.width] != a.height:
        p.error("--width and --height must select a matching 16:9 mode")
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
    if a.direct is None:
        a.direct = a.dual
    if a.direct and (not a.dual or a.rate!=1 or a.local_worker is False):
        p.error("shared direct requires dual, rate 1 and local worker. Use --no-direct for the control")
    if a.opaque is None:
        a.opaque = a.direct
    if a.secondary is None:
        a.secondary=1
    explicit_segments = a.segments is not None
    if a.segments is None:
        a.segments = 16 if a.direct else 1
    if a.compact is None:
        a.compact = a.direct
    if not a.direct and (a.segments!=1 or a.secondary!=1 or a.compact or a.opaque):
        p.error("direct lighting bands and compact probes require dual direct lighting")
    if a.pair is None:
        a.pair=a.dual and a.pace=="native" and (a.route=="play" or a.interpolate)
    if a.pair and (not a.dual or a.pace!="native"):
        p.error("motion pairing prefetch needs native dual pacing")
    if a.early is None:
        a.early = a.direct and a.transfer == "both"
    if a.early and (not a.direct or a.transfer!="both"):
        p.error("early transfer needs shared direct lighting and --transfer both")
    if a.paths is None:
        a.paths = prefs.get("paths",1)
    if a.bounces is None:
        a.bounces = prefs.get("bounces",4)
    if a.adaptive is None:
        a.adaptive = a.dual and a.early and bool(prefs.get("adaptive",1))
    if a.adaptive and not a.legacy and not a.early:
        p.error("P6.1 requires direct lighting and early DMA. Use --no-adaptive with other paths.")
    if a.compress is None:
        a.compress = bool(a.hybrid)
    if a.hybrid is None:
        a.hybrid = a.compress
    if a.hybrid and not a.compress:
        p.error("--hybrid requires compression")
    if a.compress and not (a.dual and a.early and a.transfer=="both" and a.direct):
        p.error("compressed packets need dual direct lighting with early transfer on both GPUs")
    if a.balance is None:
        a.balance = a.adaptive
    if a.bands is None:
        a.bands = a.adaptive and not explicit_segments
    if (a.bands or a.balance) and not a.adaptive:
        p.error("P6.1 policies require adaptive scheduling")
    if a.bands and a.segments<4:
        p.error("adaptive bands require at least 4 starting segments")
    if a.local_worker is None:
        a.local_worker = a.dual
    if a.scene is None:
        a.scene = a.dual
    if a.raster is None:
        a.raster = a.dual and a.local_worker
    if (a.scene or a.raster) and not a.dual or (a.raster and not a.local_worker):
        p.error("scene reuse needs a dual draw and raster pruning needs a local worker")
    if a.split is None:
        a.split = prefs.get("split",54) if a.dual else 0
    if a.profile and a.dual:
        a.pref_adaptive=int(a.adaptive)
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


def launch(a):
    manifest = json.loads((BUILD/"manifest.json").read_text())
    if digest(EXE) != manifest["exe"]:
        raise ValueError("P6.1 executable mismatch")
    disc = ROOT/"inputs/DATA"
    info = baseline.check_disc(disc)
    if info["dol_sha256"] != "abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281":
        raise ValueError("game input mismatch")
    out = ROOT/"runs"/a.id
    out.mkdir(exist_ok=False)
    print(f"P6.1 run: {out}",flush=True)
    play = a.route == "play"
    nand = ROOT/"runs/p61-play-data/nand" if play else out/"nand"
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
        if a.soak or a.trial or a.motion_audit:
            if a.route=="cove":
                cmd.extend(["--stick","0,0@f4440"])
            for index in range(4500,15301,180):
                cmd.extend(["--press",f"A@f{index}"])
        if a.soak:
            flags["SB4_CTL"]=str(out/"control.txt")
    cmd = window_args(cmd,a)
    flags.update(SB4_P4_BOUNCES=str(a.bounces), SB4_P5_FG=str(a.fg), SB4_P5_LOG="1")
    flags.update(SB4_P67_PACE=a.pace, SB4_P67_LOG="0" if play else "1")
    if a.native_hz:
        flags["SB4_P5_NATIVE_HZ"] = str(a.native_hz)
    if a.profile:
        flags.update(SB4_P5_PROFILE=str(profile_path().absolute()), SB4_P5_PREF_MODE="mgpu" if a.dual else "single",
                     SB4_P5_PREF_SPLIT=str(a.pref_split), SB4_P5_PREF_ADAPTIVE=str(a.pref_adaptive))
    result = dict(mode="play" if play else "capture" if a.images else "timing", passed=False,
                  requested=vars(a), dual=a.dual, fallback=None)
    try:
        result["kit"] = {}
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
            flags.update(SB4_P61_SCENE=str(int(a.scene)),SB4_P61_RASTER=str(int(a.raster)))
            flags["SB4_P610"]=str(int(a.compress))
            flags["SB4_P610_HYBRID"]=str(int(a.hybrid))
            flags.update(SB4_P68_BALANCE=str(int(a.balance)),SB4_P68_BANDS=str(int(a.bands)))
            if a.pair:
                flags["SB4_P67_PAIR"]="1"
            if a.early:
                flags["SB4_P63"]="1"
            if a.direct:
                flags.update(SB4_P62="1",SB4_P67="1",SB4_P67_OPAQUE=str(int(a.opaque)),SB4_P67_SECONDARY=str(a.secondary),SB4_P67_SEGMENTS=str(a.segments),
                             SB4_P67_COMPACT=str(int(a.compact)))
            flags.update(SB4_P2_MIRROR="1",SB4_P3="1",SB4_P41_MODE=a.transfer)
            if a.adaptive:
                flags["SB4_ADAPTIVE"]="1"
                if not a.legacy:
                    flags["SB4_P64"]="1"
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
            if shutil.disk_usage(out).free < 4_000_000_000 + a.width**2*(100 if a.direct else 64)*len(a.frames):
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
                if k.startswith(("SB4_P3","SB4_P41","SB4_P62","SB4_P63","SB4_P64","SB4_P68","SB4_P610","SB4_P61_")) or k in ("SB4_P2_MIRROR","SB4_ADAPTIVE","SB4_LOCAL_WORKER"):
                    del flags[k]
            print("Dual initialization failed, starting single",flush=True)
            for k in ("SB4_P67","SB4_P67_SEGMENTS","SB4_P67_COMPACT","SB4_P67_SECONDARY","SB4_P67_OPAQUE","SB4_P67_PAIR"):
                flags.pop(k,None)
            log=execute()
        if digest(EXE)!=manifest["exe"]:
            raise ValueError("program changed during run")
        if a.stale or any(tag in log for tag in ("[p41-error]", "[p3-error]", "[crash]", "[p2-error]",
                "[p4-error]", "[p45-error]", "[adaptive-error]", "[local-error]", "path tracing is off")):
            raise ValueError("injection test or render failure, see game.log")
        if result["dual"] and ("[p3-ready]" not in log or "[p3-bridge]" not in log or "[p41-dma]" not in log):
            raise ValueError("missing live dual bridge evidence")
        direct = bool(result["dual"] and a.direct)
        if direct != ("[p62-transfer]" in log) or "[p62-error]" in log:
            raise ValueError("actual direct-light transfer differs from requested mode")
        if direct and a.frames:
            reads=[dict(x.split("=",1) for x in line.split()[1:])
                    for line in log.splitlines() if line.startswith("[p62-readback] ")]
            missing = set(a.frames) - {int(r["game_frame"]) for r in reads}
            if missing:
                raise ValueError(f"No direct readback on frames {sorted(missing)}. For exact samples omit --interpolate.")
            if any(r["equal"]!="1" for r in reads) or "full_split_equal=false" in log:
                raise ValueError("Unequal direct or bounce planes. Run check.py on this capture.")
        early = bool(direct and a.early)
        events = log.count("[p63-early] ")
        if "[p63-error]" in log or (early and events != 2*log.count("[p62-transfer] ")) or (not early and events):
            raise ValueError(f"P6.1 inconsistent DMA evidence ({events} timestamps)")
        result.update(direct=direct,early=early,early_samples=events)
        scheduler = ("single" if not result["dual"] else "fixed" if not a.adaptive else
                     "legacy" if a.legacy else "p64")
        plans = log.count("[p44-plan] ")
        feedback = log.count("[p64-plan] ")
        expected = log.count("[p3-bridge] ") if scheduler in ("p64","legacy") else 0
        if "[p64-error]" in log or plans!=expected or feedback!=(expected if scheduler=="p64" else 0):
            raise ValueError(f"Incorrect {scheduler} scheduler evidence {plans}, {feedback}, expected {expected}")
        if "[p67-error]" in log or log.count("[p67-direct] ")!=(2*log.count("[p3-bridge] ") if direct else 0):
            raise ValueError("unexpected P6.1 lighting evidence")
        result["prune"]=dict(scene=result["dual"] and a.scene,raster=result["dual"] and a.raster)
        for key,on in result["prune"].items():
            if bool("[p61-"+key+"] " in log)!=on:
                raise ValueError(f"missing or unexpected P6.1 {key} evidence")
        result["compress"]=bool(direct and a.compress)
        result["hybrid"]=bool(direct and a.hybrid)
        if log.count("[p610-wire] ")!=(log.count("[p3-bridge] ")*4 if result["compress"] else 0):
            raise ValueError("missing or unexpected compressed packets")
        result["policy"]=dict(balance=direct and a.balance,bands=direct and a.bands)
        for key,tag in (("balance","[p68-balance] "),("bands","[p68-plan] ")):
            if log.count(tag)!=(expected if result["policy"][key] else 0):
                raise ValueError(f"missing or unexpected {tag} decisions")
        result["lighting"]=dict(opaque=direct and a.opaque,secondary=a.secondary if direct else 1,segments=a.segments if direct else 1,compact=direct and a.compact)
        if direct:
            issued=log.count("[p3-bridge] ")*2
            if (log.count("[p67-secondary] ")!=issued or log.count("[p67-opaque] ")!=issued):
                raise ValueError("incomplete bounce scheduling log")
        result["pair"]=result["dual"] and a.pair
        result["pace"]=a.pace
        result["pace_events"]=policy.verify(log.splitlines(),a.pace,not play)
        result.update(scheduler=scheduler,plans=plans)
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


def start(a):
    if not a.soak:
        return launch(a)
    out=ROOT/"runs"/a.id
    if out.exists():
        raise FileExistsError(out)
    # Share the exact two-witness, 180-second protocol with P6.5.
    api=module("p65_observer",ROOT/"tools/p65/live.py")
    when=api.ROUTES[a.route][0]-48
    stop=threading.Event()
    errors=[]
    def observer():
        while not stop.wait(.05):
            if (out/"plan.json").is_file():
                try:
                    api.observe(out,when,True,stop,errors)
                except Exception as exc:
                    errors.append(repr(exc))
                return
    watcher=threading.Thread(target=observer,daemon=True)
    watcher.start()
    try:
        launch(a)
    finally:
        stop.set()
        watcher.join(8)
        if out.exists():
            baseline.save(out/"monitor.json",dict(mode="soak",request_at=when,errors=errors,
                 witness=(out/"scene.png").is_file(),end_witness=(out/"end.png").is_file(),sensor_period_s=3))
    if not all((out/f).is_file() for f in ("scene.png","end.png")):
        raise ValueError("missing in-level screenshots for stability verification")


if __name__=="__main__":
    try:
        start(parse(sys.argv[1:]))
    except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as e:
        sys.exit(f"FAIL: {e}")
