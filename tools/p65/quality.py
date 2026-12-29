"""Verify P6.5 scene coverage and P6.4 seven-plane native captures offline.

python -B tools/p65/quality.py p64-sky-01 p65-cove-raw-01 p65-lava-raw-01 p65-hub-raw-01

The independent route fingerprints below are coarse checks for a wrong scene,
not pixel references. Pixel equality always uses the same draw's whole-image
shader result. A scene.json attestation is required for a passing scene.
"""
import argparse
import csv
import importlib.util
import json
from pathlib import Path
import re
import struct
import sys

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("_p65_p64_check", HERE.parent/"p64/check.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)
ROOT, require, match = check.ROOT, check.require, check.match
digest = check.build.digest
p5 = check.p63.legacy.run
np = check.p63.audit.np
WIDTH, HEIGHT = 3840, 2160
PIXELS = WIDTH*HEIGHT
PLANES = ("direct","shade","highlight","guide","motion","around","specular")
SCENES = {"sky":("IslandFleetGalaxy",4000), "cove":("StarCreekGalaxy",4200),
          "lava":("KachikochiLavaGalaxy",4200), "hub":("MarioFaceShipGalaxy",3600)}
# Reference shown draws from frames.csv, records, corners from constants.bin,
# and full-resolution Met occupancy. Hub has two independent P0 frame logs
# and a PNG at each sample but no matching full-resolution Met readback.
REFERENCE = {
    "sky":  {3800:(949,907,422160,.737), 4000:(948,906,422166,.738)},
    "cove": {3800:(1472,1387,240357,.998), 4200:(1563,1506,250473,.895), 4380:(2040,1981,256101,.868)},
    "lava": {3900:(1109,997,227418,.861), 4200:(1174,1104,228870,.859)},
    "hub":  {3360:(693,None,None,None), 3600:(817,764,153420,None), 3840:(712,None,None,None)},
}
SOURCES = {"sky":["p2-sky-mirror-01"], "cove":["p2-cove-mirror-01","p41-cove"],
           "lava":["p2-lava-mirror-01"],
           "hub":["p0-hub-4k-01","p0-diag-hub-01","p0-hub-img-01","p65-hub-fixed-01"]}


def read(path):
    def unique(items):
        require(len(items)==len(dict(items)), f"duplicate JSON key in {path}")
        return dict(items)
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def validate_run(folder, plan, report):
    opts = plan["options"]
    route = opts["route"]
    require(route in SCENES, "not a calibrated P6.5 route")
    match(opts, id=folder.name, width=WIDTH, height=HEIGHT, rate=1, paths=4, bounces=4,
          dual=True, local_worker=True, early=True, direct=True, adaptive=True, legacy=False,
          fg=0, upscale="off", transfer="both", interpolate=False, images=False)
    frames = opts["frames"]
    require(frames and len(set(frames)) == len(frames) and set(REFERENCE[route]) <= set(frames),
            f"missing or repeated {route} anchors {list(REFERENCE[route])}")
    a = argparse.Namespace(**opts)
    script = p5.baseline.parse_args([a.id, "--disc",str(ROOT/"inputs/DATA"),"--game",str(check.build.EXE),
            "--width","1920","--seconds",str(a.seconds),"--rate","1","--mode","timing",
            "--new-file","--stage-anywhere",*p5.ROUTES[a.route]])
    script.paths = a.paths
    command, env = p5.baseline.launch_args(script, folder)
    env.update(SB4_P4_BOUNCES="4",SB4_P5_FG="0",SB4_P5_LOG="1",SB4_P63="1",SB4_P62="1",
               SB4_P2_MIRROR="1",SB4_P3="1",SB4_P41_MODE="both",SB4_ADAPTIVE="1",SB4_P64="1",
               SB4_LOCAL_WORKER="1",SB4_P2_SPLIT=str(a.split),
               SB4_P2_FRAMES=",".join(map(str,sorted(frames))))
    if "SB4_CTL" in plan["env"]:
        env["SB4_CTL"]=str(folder/"control.txt")
    if a.flip:
        env["SB4_P3_FLIP"]="1"
    if a.reverse:
        env["SB4_P3_REVERSE"]="1"
    require(plan["command"]==p5.window_args(command,a) and
            plan["env"]==env and
            plan["settings"]==p5.settings(a)==(folder/"settings.toml").read_text(encoding="utf-8"),
            "changed native settings, input script or isolated save path")
    require(plan["build"]==read(check.build.BUILD/"manifest.json") and
            plan["input"]==dict(game_id="SB4E01",entry="0x80004050",
            dol_sha256="abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281"),
            "wrong P6.4 build or game")
    match(report["actual"], reused=0, interpolated=0, dlss_calls=0, fg_armed=0, fg_reported=0)
    return route


def scene_proof(path, route, exe, log):
    if not path.exists():
        return None
    p = read(path)
    stage, frame = SCENES[route]
    match(p, confirmed=True, route=route, frame=frame, exe_sha256=exe, log_sha256=log)
    require(p["stage"] in (stage,stage+":1@f2620") and isinstance(p["evidence"],str)
            and p["evidence"].strip(), "unconfirmed or mismatched stage evidence")
    return dict(sha256=digest(path),attestation=p)


def screenshot(folder, plan, route, log, attestation):
    # The controller asks for a screenshot near the anchor, independently of
    # the exact-frame raw image pair. Older unmonitored Sky captures have none.
    commands = [s for s in log.splitlines() if s.startswith("ctl: ")]
    if "SB4_CTL" not in plan["env"]:
        require(not commands, "unexpected external commands")
        return None
    path = plan["env"]["SB4_CTL"]
    require(len(commands)==3 and re.fullmatch(r"ctl: reading commands from "+re.escape(path)+
            r" \(process \d+\)",commands[0]), "invalid control initialization")
    shot = re.fullmatch(r"ctl: shot scene\.png asked for at frame (\d+)",commands[1])
    written = re.fullmatch(r"ctl: shot scene\.png written, frame (\d+)",commands[2])
    target = SCENES[route][1]
    require(shot and written and target-48 <= int(shot[1]) <= int(written[1]) <= target+48,
            "missing or mistimed scene witness")
    stats = read(folder/"monitor.json")
    match(stats, mode="raw",request_at=target-48,errors=[],witness=True)
    png = folder/"scene.png"
    with png.open("rb") as file:
        require(file.read(8)==b"\x89PNG\r\n\x1a\n" and png.stat().st_size>100, "bad scene PNG")
    image = digest(png)
    if attestation:
        require(attestation["attestation"].get("image_sha256",image)==image, "scene PNG hash differs")
    return dict(image_sha256=image, requested_at=int(shot[1]), written_at=int(written[1]),
                monitor_sha256=digest(folder/"monitor.json"))


def verify_transition(log, route, warp):
    stage, _ = SCENES[route]
    requested = stage+":1@f2620"
    require(warp==p5.baseline.warp_report(log,requested) and
            warp["issued"]==[dict(stage=stage,frame=2620)] and
            len(warp["selected"])==1 and warp["selected"][0]["scenario"]==1 and
            warp["selected"][0]["after"]>0 and len(warp["log"])==2 and
            warp["log"][0].startswith("[warp] asked for "), "missing or different scene selection")
    receipts = {
        "sky":[f"press at frame {n}" for n in (3000,3180,3360,3540,3720)],
        "cove":["stick at 0,1 from frame 3850","hold of 0x800 from frame 4030"],
        "hub":["stick at -0.5,-0.5 from frame 3639","press at frame 3651"],
        "lava":[],
    }
    after = log.split(warp["log"][1],1)[1]
    require(all("[input] scripted "+s+"\n" in after for s in receipts[route]), "missing scripted input")
    require(not re.search(r"^ctl: (?!reading commands from |shot )",log,re.M), "unscripted control input")
    # The warp uses a separate simulation counter. Use line order for the
    # transition, then the actual presented game frame for the capture.
    plans = check.p63.audit.records(after,"p64-plan")
    cuts = [p for p in plans.values() if p["reset"]==p["cut"]==1
            and p["game_frame"]<min(REFERENCE[route])]
    require(cuts,"no post-selection camera cut before scene samples")
    presented = check.p63.audit.records(after,"p5-present",("game_frame",))
    for frame in REFERENCE[route]:
        match(presented[frame,], traced=1, reused=0, interpolated=0, fg=0, armed=0, reported=0)
    return cuts[0], plans


def verify_planes(sample, work):
    m = sample["meta"]
    match(m, width=WIDTH, rows=HEIGHT, trace_width=WIDTH, trace_height=HEIGHT, rate=1, phase=0,
          paths=4, bounces=4, full_split_equal=True, direct_equal=True)
    require(sample["passed"] is True and set(sample["images"])==set(PLANES),"missing image pair")
    hashes = {}
    for plane, image in sample["images"].items():
        match(image, changed=0, seam=0, worker_rows_changed=0, primary_rows_changed=0, first=None)
        require(image["rmse"]==image["max_abs"]==0 and
                image["full_sha256"]==image["split_sha256"] and
                re.fullmatch("[0-9a-f]{64}", image["full_sha256"]), f"unequal or invalid {plane} pair")
        hashes[plane] = image["full_sha256"]
    match(work,game_frame=m["game_frame"],trace_frame=m["trace_frame"],
          hits=sample["hits"],remote_hits=sample["worker_hits"])
    p, w = sample["counters"]
    for i, (actual,expected) in enumerate(((p,work["primary"]),(w,work["worker"]))):
        match(actual, worker=i, game_frame=m["game_frame"], trace_frame=m["trace_frame"], **expected)
    require(p["written"]+w["written"]==PIXELS and p["evaluated"]+p["skipped"]==sample["hits"]
            and w["evaluated"]-w["retained"]==p["skipped"]+p["retained"]==sample["worker_hits"],
            "direct ownership or counters differ from Met")
    return hashes


def reference(route, frame, draws, records, corners, hits):
    draws0, records0, corners0, occupancy = REFERENCE[route][frame]
    # Particle counts vary slightly across launches. Keep the deviations,
    # allowing 5% draw/record drift and 2% corner drift around the route.
    require(abs(draws-draws0) <= draws0*.05, f"wrong shown draw count at {frame}")
    if records0 is not None:
        require(abs(records-records0) <= records0*.05 and abs(corners-corners0) <= corners0*.02,
                f"geometry unlike {route} at {frame}")
    # Hub is largely open sky, so only gate on a substantial visible deck.
    # Other levels have independent lower-resolution first-hit maps.
    require(0 < hits <= PIXELS and
            (hits >= PIXELS*.20 if occupancy is None else abs(hits/PIXELS-occupancy) <= .08),
            f"unexpected first-hit coverage in {route} at {frame}")
    return dict(draws=draws0, records=records0, corners=corners0, hit_fraction=occupancy,
                draw_delta=draws-draws0, record_delta=None if records0 is None else records-records0,
                corner_delta=None if corners0 is None else corners-corners0)


def scene_samples(folder, route, proof, plans):
    frames = REFERENCE[route]
    draws = {}
    with (folder/"frames.csv").open(newline="",encoding="utf-8-sig") as file:
        for r in csv.DictReader(file):
            n = int(r["game_frame"])
            if n in frames and r["shown"]=="1":
                require(n not in draws and not r["t"], "duplicate or interpolated presentation")
                draws[n] = int(r["draws"])
    work = {w["trace_frame"]:w for w in proof["work"]}
    selected = []
    for s in proof["samples"]:
        m = s["meta"]
        g, t = m["game_frame"], m["trace_frame"]
        hashes = verify_planes(s,work[t])
        if g not in frames:
            continue
        match(plans[t,], game_frame=g, resources=m["resources"], split_y=m["split_y"], audit=1)
        stem = folder/"p2"/f"primary-g{g}-t{t}"
        constants = stem.with_suffix(".constants.bin")
        require(digest(constants)==s["hashes"]["constants"], "constants changed after readback")
        corners = struct.unpack("<32I", constants.read_bytes())[16]
        ref = reference(route,g,draws[g],m["records"],corners,s["hits"])
        require(work[t]["primary"]["skipped"]>0 and 0 < s["worker_hits"] < s["hits"],
                f"empty delegated or primary hit area at {g}")
        direct = np.memmap(stem.with_suffix(".full_direct.bin"),dtype="<f2",mode="r",shape=(HEIGHT,WIDTH,4))
        # Count actual RGB lighting at surface hits. Alpha alone marks hits.
        lit = 0
        for offset in range(0,HEIGHT,128):
            part = direct[offset:offset+128]
            lit += int(np.count_nonzero((part[:,:,3]>0) & np.any(part[:,:,:3]>0,axis=2)))
        require(lit>0, f"unlit scene at {g}")
        selected.append(dict(game_frame=g,trace_frame=t,resources=m["resources"],draws=draws[g],
            records=m["records"],corners=corners,parts=m["parts"],reference=ref,split_y=m["split_y"],
            hits=s["hits"],lit_hits=lit,worker_hits=s["worker_hits"],hit_fraction=s["hits"]/PIXELS,
            counts=work[t],changed=0,seam=0,pairs=hashes,met_sha256=s["hashes"]["met"]))
    require([s["game_frame"] for s in selected]==list(frames),"unmatched stage captures")
    return selected


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    plan, report = (read(folder/file) for file in ("plan.json","report.json"))
    route = validate_run(folder,plan,report)
    log = (folder/"game.log").read_text(encoding="utf-8",errors="replace")
    cut, plans = verify_transition(log,route,report["warp"])
    proof = check.evaluate(name)
    require(proof["passed"] and proof["schema"]=="faceship.p64.live.v1" and not proof["timing_only"]
            and proof["schedule"]["mode"]=="p64", "missing P6.4 native evidence")
    archived = folder/"p64-check.json"
    if archived.exists():
        require(read(archived)==json.loads(json.dumps(proof,allow_nan=False)), "saved P6.4 result differs")
    samples = scene_samples(folder,route,proof,plans)
    attestation = scene_proof(folder/"scene.json",route,proof["exe"],proof["log_sha256"])
    witness = screenshot(folder,plan,route,log,attestation)
    return dict(schema="faceship.p65.quality.v1",id=name,route=route,stage=SCENES[route][0],
        passed=attestation is not None,quality_passed=True,scene_confirmed=attestation is not None,
        proof=attestation,witness=witness,exe_sha256=proof["exe"],log_sha256=proof["log_sha256"],
        plan_sha256=proof["plan_sha256"],report_sha256=proof["report_sha256"],
        frames_sha256=digest(folder/"frames.csv"),references=SOURCES[route],post_select_cut=cut,
        native=dict(width=WIDTH,height=HEIGHT,rate=1,paths=4,bounces=4,fg=0,upscale="off"),
        sampled_frames=proof["summary"]["audit_frames"],scene_pairs=len(samples)*len(PLANES),
        checked_pairs=len(proof["samples"])*len(PLANES),changed=0,seam=0,samples=samples)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--check",action="store_true",help="verify without writing")
    args = parser.parse_args(argv)
    pending = []
    for name in args.ids:
        result = evaluate(name)
        out = ROOT/"runs"/name/"quality.json"
        data = json.dumps(result,indent=2,allow_nan=False)
        print(name,result["route"],"scene pairs",result["scene_pairs"],"all pairs",result["checked_pairs"],
              "changed",result["changed"],"seam",result["seam"],"confirmed",result["scene_confirmed"])
        for s in result["samples"]:
            print("  frame",s["game_frame"],"draws",s["draws"],"records",s["records"],
                  "corners",s["corners"],"hits",s["hits"],"worker",s["worker_hits"])
        if not result["passed"]:
            pending.append(name)
        elif out.exists():
            require(read(out)==result,"saved quality result differs")
        elif not args.check:
            with out.open("x",encoding="utf-8") as file:
                file.write(data+"\n")
    require(not pending, f"missing scene.json for {pending}")


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
