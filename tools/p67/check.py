"""Recheck P6.7 scripted native image captures or P6.5-style soak logs offline.

python -B tools/p67/check.py RUN_ID [RUN_ID ...] [--check]
--check never writes. --diagnostic additionally permits a short or unattested
soak to be inspected, without treating it as passing evidence.
"""
import argparse
from collections import Counter
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location("_p67_offline_"+name, file)
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


def dependencies():
    # Give the old verifier its own modules. Only the executable, manifest
    # and build paths change; the original matcher and thresholds still run.
    path = sys.path.copy()
    previous = sys.modules.get("stability_trace")
    try:
        b = load("build", HERE/"build.py")
        src = HERE.parent/"p65"
        trace = load("stability_trace",src/"stability_trace.py")
        sys.modules["stability_trace"] = trace
        soak = load("stability",src/"stability.py")
        trace.require(b.ROOT==trace.p64.ROOT and b.COMMIT==trace.p64.build.COMMIT,
                      "P6.7 source tree or upstream commit changed")
        trace.p64.build = b
        return b, trace.p64, soak
    finally:
        sys.path[:] = path
        if previous is None:
            sys.modules.pop("stability_trace",None)
        else:
            sys.modules["stability_trace"] = previous


build, p64, stability = dependencies()
p63 = p64.p63
ROOT, require, match = build.ROOT, p64.require, p64.match
read, digest = stability.read, stability.digest


def reference_pass(src):
    # Pin the submitted reference, both readbacks and the clearing of history
    # statistics/poison to the untouched P6.4 block. The experiment may only
    # select a different pipeline after the reference has finished recording.
    begin = "if n == 0 && p62_active {"
    end = "d.cmd_clear_color_image(cmd,targets.direct.image"
    require(src.count(begin)==1,"missing full-image reference")
    body = src.split(begin,1)[1]
    require(end in body, "reference direct was not cleared")
    body = body[:body.index(end)]
    dispatch = "d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);"
    require(body.count(dispatch)==2 and "cmd_dispatch_base" not in body,
            "expected one full direct and one full bounce dispatch")
    keys = ("if p62_audit {","if !p3_worker {","COMPUTE,direct);",dispatch,
            "COMPUTE,bounce);","Constants,corners) as u32,&[0;4]",dispatch,
            "rb.copy(d,cmd,targets", "p62_copy(d, cmd, targets", "self.openness.buffer,offset,8,0")
    pos = 0
    for key in keys:
        pos = body.index(key,pos)+len(key)
    return hashlib.sha256(body.encode()).hexdigest()


def source_evidence(manifest):
    base = read(ROOT/"build/p64/manifest.json")
    shader = "crates/render/shaders/pathtrace.wgsl"
    compact = "crates/render/shaders/direct_compact.wgsl"
    trace = "crates/render/src/trace.rs"
    original = ROOT/"build/p64/src"/trace
    actual = build.TREE/trace
    require(manifest==read(build.BUILD/"manifest.json") and
            manifest["exe"]==digest(build.EXE) and manifest["commit"]==base["commit"]==build.COMMIT,
            "P6.7 manifest, upstream revision or executable differs")
    require(digest(build.TREE/shader)==manifest["sources"][shader]==base["sources"][shader]
            and digest((build.TREE/shader).with_suffix(".spv"))==manifest["pathtrace"]==
            manifest["p64_pathtrace"]==base["pathtrace"], "the reference shader changed")
    require(digest(original)==base["sources"][trace] and digest(actual)==manifest["sources"][trace],
            "audit code differs from build manifest")
    require(digest(build.TREE/compact)==manifest["sources"][compact]
            and digest((build.TREE/compact).with_suffix(".spv"))==manifest["direct_compact"],
            "compact shader differs from manifest")
    variant = (build.TREE/compact).read_text(encoding="utf-8")
    expected = load("compact",HERE/"direct_compact.py").shader((build.TREE/shader).read_text(encoding="utf-8"))
    require(variant==expected, "compact shader altered common lighting math")
    reference = reference_pass(original.read_text(encoding="utf-8"))
    src = actual.read_text(encoding="utf-8")
    require(reference_pass(src)==reference and
            src.index("let [mut direct, bounce, layer, pick, fix] = pipelines;") <
            src.index("if n == 0 && p62_active {") <
            src.index("d.cmd_clear_color_image(cmd,targets.direct.image") <
            src.index("let variant = self.p67_compact_pipeline.") <
            src.index("job.dense(d,cmd);"), "audit dispatch altered or compact pipeline bound too early")
    return dict(reference_sha256=reference,shader_sha256=manifest["pathtrace"],
                compact_shader_sha256=manifest["direct_compact"],
                trace_sha256=manifest["sources"][trace])


def settings(plan, report):
    a = plan["options"]
    require(type(a.get("opaque")) is bool,"opaque mode")
    require(type(a.get("secondary")) is int and a["secondary"] in (1,2,4,8,16,32),"secondary target")
    require(type(a["segments"]) is int and a["segments"] in (1,2,4,8,16)
            and type(a["compact"]) is bool and type(a["soak"]) is bool
            and a["pace"] in ("native","legacy"),"invalid direct lighting or pacing mode")
    match(a, dual=True, upscale="off", fg=0, images=False, legacy=False)
    scripted = a["soak"] or a.get("trial",False)
    require(not a.get("fail_probe") and a.get("stale") is None and a["route"]!="play"
            and (not scripted or (a["interpolate"] and not a["frames"]))
            and (not a["frames"] or not a["interpolate"]),"unexpected capture or injection")
    match(plan["env"],SB4_P67_PACE=a["pace"],SB4_P67_LOG="1")
    if a["direct"]:
        match(a,local_worker=True,rate=1)
        match(plan["env"],SB4_P67="1",SB4_P67_OPAQUE=str(int(a["opaque"])),SB4_P67_SEGMENTS=str(a["segments"]),SB4_P67_SECONDARY=str(a["secondary"]),
              SB4_P67_COMPACT=str(int(a["compact"])))
        if a["adaptive"]:
            match(a,early=True,transfer="both")
    else:
        match(a,segments=1,compact=False,early=False,adaptive=False,soak=False)
        require(not {"SB4_P67","SB4_P67_SEGMENTS","SB4_P67_COMPACT"}.intersection(plan["env"]),
                "lighting enabled in no-direct control")
    require(plan["exe_sha256"]==plan["build"]["exe"] and report["requested"]==a
            and report["pace"]==a["pace"] and report["lighting"]==
            dict(segments=a["segments"],compact=a["compact"],secondary=a["secondary"],opaque=a["opaque"]), "launch/report disagree")
    return a


def verify_recipe(folder,plan,report):
    p5 = p63.legacy.run
    a = argparse.Namespace(**plan["options"])
    cmd = [a.id,"--disc",str(ROOT/"inputs/DATA"),"--game",str(build.EXE),
           "--width",str(min(a.width,1920)),"--seconds",str(a.seconds),"--rate",str(a.rate),
           "--mode","timing"]
    if a.route!="title":
        cmd += ["--new-file","--stage-anywhere",*p5.ROUTES[a.route]]
    script = p5.baseline.parse_args(cmd)
    script.paths = a.paths
    cli, env = p5.baseline.launch_args(script,folder)
    if a.soak or a.trial or getattr(a,"motion_audit",False):
        cli.extend(stability.soak_inputs(a.route))
    require(p5.window_args(cli,a)==plan["command"] and all(plan["env"].get(k)==v for k,v in env.items())
            and plan["settings"]==p5.settings(a)==(folder/"settings.toml").read_text(encoding="utf-8"),
            "changed command, route, settings or isolated save")
    match(plan["input"],game_id="SB4E01",entry="0x80004050",
          dol_sha256="abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281")
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as log:
        lines = [line.rstrip() for line in log if line.startswith("[warp]")]
    require(p5.baseline.warp_report("\n".join(lines),script.stage)==report["warp"],"warp evidence differs")
    if script.stage:
        require(len(lines)==2 and lines[0]==f"[warp] asked for {script.stage.split(':')[0]} at frame 2620"
                and re.fullmatch(r"\[warp\] scenario 1 chosen [1-9]\d* frames after",lines[1]),
                "target stage not selected")


def geometry(w,h,lo,hi,segments,compact,worker):
    """Recompute ownership using global probe pixel coordinates, including flip."""
    require(0<w<=8192 and 0<=lo<hi<=h and (lo==0) != (hi==h) and
            segments in (1,2,4,8,16) and worker in (0,1),"bad direct geometry")
    x_probes = len(range(3,w,8))
    y = range(3,h,8)
    inside = len(range(lo+(3-lo)%8,hi,8))
    if worker:
        dense, sparse = w*(hi-lo), (len(y)-inside)*x_probes
    else:
        sparse = inside*x_probes if compact else 0
        dense = w*h-sparse
    groups = ((hi-lo if worker else h)+7)//8
    n = min(segments, groups)
    bands = ",".join(f"{i*groups//n}-{(i+1)*groups//n}" for i in range(n))
    return dict(segments=segments, compact=int(compact), width=w, rows=h, lo=lo, hi=hi,
                dense=dense, sparse=sparse, groups_y=groups, dispatches=n+int(sparse>0),bands=bands)


def direct(lines, opts):
    """Check both roles at every trace, not just the samples selected for disk."""
    selected = set(opts["frames"] or ())
    plans, totals = {}, [Counter(),Counter()]
    traces = refs = 0
    order = [("p67-direct",1),("p3-dispatch",1),("p67-direct",0),("p3-bridge",None),("p3-dispatch",0)]
    index = 0
    for line in lines:
        if line.startswith(("[p67-error]", "[p66-error]", "[p66-probe]", "[p66-pace]")):
            raise ValueError(f"diagnostic or failed launch: {line[:100]}")
        if not line.startswith(("[p67-direct] ","[p3-bridge] ","[p3-dispatch] ")):
            continue
        row = stability.fields(line)
        n = row["trace_frame"]
        require(n==traces+1, f"misordered direct metadata at trace {n}")
        require((line.partition(" ")[0][1:-1],row.get("worker"))==order[index],
                f"direct job or submission out of order at {n}")
        index = (index+1)%len(order)
        if line.startswith("[p67-direct] "):
            role = row["worker"]
            require(role in (0,1) and role not in plans, f"extra direct dispatch {n}")
            plans[role] = row
        elif line.startswith("[p3-bridge] "):
            require("b" not in plans, f"duplicate bridge {n}")
            plans["b"] = row
        elif not row["worker"]:
            require(set(plans)=={0,1,"b"}, f"missing direct dispatch at trace {n}")
            b = plans["b"]
            w,h,split = b["width"], b["height"], b["split"]
            lo,hi = (0,split) if opts["flip"] else (split,h)
            audit = int(b["game_frame"] in selected)
            match(b,width=opts["width"],reverse=int(opts["flip"]),rate=1,bytes=w*(hi-lo)*24)
            for role,key in enumerate(("primary_f","worker_f")):
                expected = geometry(w,h,lo,hi,opts["segments"],opts["compact"],role)
                match(plans[role], game_frame=b["game_frame"],slot=b[key],audit=audit,
                      reference=audit*(1-role), **expected)
                totals[role].update({k:expected[k] for k in ("dense","sparse","dispatches")})
            traces += 1
            refs += audit
            plans.clear()
    require(traces and not plans and index==0, "no complete P6.7 trace stream")
    return dict(traces=traces,references=refs,segments=opts["segments"],compact=opts["compact"],
                primary=dict(totals[0]),worker=dict(totals[1]))


def verify_images(result, schedule):
    samples, work = result["samples"], result["work"]
    require(len(samples)==len(work)==schedule["references"]==result["summary"]["audited"] and
            result["summary"]["traces"]==result["dma"]["traces"]==schedule["traces"],
            "incomplete audit or transfer count")
    by_trace = {r["trace_frame"]:r for r in work}
    planes = set(p63.audit.PLANES)
    require(len(planes)==7 and len(by_trace)==len(samples),"unexpected plane or capture count")
    for sample in samples:
        m = sample["meta"]
        counts = by_trace.pop(m["trace_frame"])
        match(m,full_split_equal=True,direct_equal=True,rate=1,phase=0)
        require(sample["passed"] is True and set(sample["images"])==planes and
                len(sample["openness"])==8 and len(sample["counters"])==2 and
                0<=sample["worker_hits"]<=sample["hits"]<=m["rows"]*m["width"],
                "incomplete output, first hits or openness")
        for plane, image in sample["images"].items():
            match(image,changed=0,seam=0,worker_rows_changed=0,primary_rows_changed=0,first=None)
            require(image["rmse"]==image["max_abs"]==0 and
                    image["full_sha256"]==image["split_sha256"] and
                    re.fullmatch("[0-9a-f]{64}",image["full_sha256"]), f"unequal {plane}")
        match(counts,game_frame=m["game_frame"],hits=sample["hits"],remote_hits=sample["worker_hits"])
        for role,name in enumerate(("primary","worker")):
            match(sample["counters"][role],worker=role,game_frame=m["game_frame"],
                  trace_frame=m["trace_frame"],**counts[name])
    return dict(pairs=len(samples)*len(planes),seam=0 if samples else None,
                changed=0 if samples else None,planes=sorted(planes),full_references=len(samples))


def verify_pace(folder, opts):
    policy = load("pace",HERE/"pace.py")
    timing = load("model",build.P66/"baseline.py")
    turns = {}
    window_start = None
    def lines():
        nonlocal window_start
        with (folder/"game.log").open(encoding="utf-8",errors="replace") as stream:
            for line in stream:
                if opts.get("soak") and window_start is None and line.startswith("[p5-present] "):
                    shown = stability.fields(line)
                    if shown["game_frame"]>=stability.START:
                        window_start = shown["us"]
                if line.startswith("[p67-pace] "):
                    r = policy.parse(line)
                    n = r["game_frame"]
                    require(n==len(turns)+1 and not (r["fast"] or r["fixed"] or r["frozen"] or r["vr"]),
                            f"unexpected timing mode or game sequence {n}")
                    turns[n] = r
                    yield line
    result = policy.verify(lines(),mode=opts["pace"],detailed=True)
    with (folder/"frames.csv.game.csv").open(newline="",encoding="utf-8-sig") as file:
        arrivals = list(csv.DictReader(file))
    require(len(turns)==len(arrivals)>0,"pacing log and game CSV differ")
    # At full native speed the game uses the 1% share in behind or
    # non-interpolated mode, and 5% otherwise. Keep the 120-frame history
    # even when the new policy bypasses a frame's requested hold.
    behind = {n:bool(r["behind"] or not r["interpolating"]) for n,r in turns.items()}
    targets = timing.predicted_hold(arrivals,behind)
    differences = []
    for n,a in enumerate(arrivals,1):
        r = turns[n]
        require(int(a["game_frame"])==n and bool(a["due_us"])==bool(r["due"]) and
                r["actual_us"]<=int(a["at_us"])-int(a["received_us"])+2,
                f"pacing release has no matching frame arrival {n}")
        if n>120:
            delta = r["planned_us"]-targets.get(n,0)
            require(abs(delta)<=3, f"wrong baseline deadline at {n}")
            differences.append(delta)
    summary = dict(mode=opts["pace"],events=len(turns),policy=result,deadline_error_us=timing.dist(differences))
    if window_start is not None:
        clean = [r for r in turns.values() if window_start<=r["release_us"]<window_start+180_000_000]
        applied = [r for r in clean if r["applied"]]
        summary["first_180_seconds"] = dict(start_us=window_start,events=len(clean),applied=len(applied),
            eligible=sum(r["eligible"] for r in clean),held=sum(r["held"]>0 for r in clean),
            planned_wait_removed_us=sum(r["planned_us"]-r["applied_us"] for r in clean),
            immediate_release_us=timing.dist(r["actual_us"] for r in applied))
    return summary


def soak_result(result, schedule):
    stats = result["statistics"]
    require(stats["full_run"]["completed_traces"]==schedule["traces"] and
            schedule["references"]==0 and result["required_seconds"]==180,
            "wrong stability transfer count, audit or duration")
    if not stats["first_180_seconds"]["complete"]:
        result["reasons"].append("clean 180-second interval incomplete")
    if not result["scene"].get("end_confirmed"):
        result["reasons"].append("end of soak was not confirmed")
    return dict(result,schema="faceship.p67.stability.v1",passed=result["passed"] and not result["reasons"])


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    signature = {f:(folder/f).stat().st_mtime_ns for f in stability.FILES}
    plan, report = (read(folder/f) for f in ("plan.json","report.json"))
    opts = settings(plan,report)
    verify_recipe(folder,plan,report)
    sources = source_evidence(plan["build"])
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as stream:
        if opts["direct"]:
            schedule = direct(stream,opts)
        else:
            require(not any(line.startswith(("[p67-direct]","[p67-error]","[p66-probe]")) for line in stream),
                    "unexpected direct job in control")
            schedule = dict(segments=1,compact=False,enabled=False)
    pacing = verify_pace(folder,opts)
    require(pacing["policy"]==report["pace_events"],"recorded pacing counters differ")
    if opts["soak"]:
        result = soak_result(stability.evaluate(name,180),schedule)
        require(pacing["first_180_seconds"]["start_us"]==
                result["statistics"]["first_180_seconds"]["present"]["start_us"],
                "inconsistent clean timing epoch")
    else:
        result = p64.evaluate(name)
        if opts["direct"]:
            result.update(schema="faceship.p67.live.v1",image_check=verify_images(result,schedule))
        else:
            schedule["traces"]=result["summary"]["traces"]
            result.update(schema="faceship.p67.control.v1",image_check=dict(pairs=0,seam=None))
    require(all((folder/f).stat().st_mtime_ns==stamp for f,stamp in signature.items()),
            "run files changed during replay")
    if opts["direct"]:
        extra=load("subcheck",HERE/"subcheck.py").evaluate(name)
        require(extra["traces"]==schedule["traces"],"secondary trace count mismatch")
        schedule["secondary"]=extra
        schedule["opaque"]=load("opaque_check",HERE/"opaque_check.py").evaluate(name)
    require(bool(opts.get("pair"))==(plan["env"].get("SB4_P67_PAIR")=="1"),"pairing request differs")
    pairing=load("pair_check",HERE/"pair_check.py").evaluate(folder/"game.log",opts,report)
    return dict(result,lighting=schedule,reference=sources,pace=pacing,pairing=pairing)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--check",action="store_true",help="verify without writing")
    parser.add_argument("--diagnostic",action="store_true",help="inspect only, no acceptance")
    args = parser.parse_args(argv)
    passed = True
    for name in args.ids:
        result = evaluate(name)
        passed &= result["passed"]
        soak = "statistics" in result
        out = ROOT/"runs"/name/("stability.json" if soak else "p67-check.json")
        print(name,"diagnostic" if args.diagnostic else "PASS" if result["passed"] else "FAIL",
              "traces",result["lighting"]["traces"],"segments",result["lighting"]["segments"],
              "compact",result["lighting"]["compact"],"pace",result["pace"]["mode"])
        if soak:
            window=result["statistics"]["first_180_seconds"]
            print("  window complete",window["complete"],"logic Hz",window["logic"]["hz"],
                  "present Hz",window["present"]["hz"],"reasons",result["reasons"])
        else:
            print("  reference pairs",result["image_check"]["pairs"],"seam",result["image_check"]["seam"])
        if not args.diagnostic:
            if out.exists():
                require(read(out)==json.loads(json.dumps(result,allow_nan=False)),"saved result differs")
            elif not args.check and result["passed"]:
                stability.save(out,result)
    return 0 if passed or args.diagnostic else 1


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
