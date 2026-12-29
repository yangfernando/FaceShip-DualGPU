"""Recheck P6.8 native raw captures, trial runs and uninterrupted gameplay offline.

python -B tools/p68/check.py [--check | --diagnostic] ID ...
--check does not write. --diagnostic also permits inspecting a short/incomplete
soak without treating it as passing evidence.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location("_p68_verify_"+name,file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def dependencies():
    path = sys.path.copy()
    try:
        b = load("build",HERE/"build.py")
        previous = load("p67",b.P67/"check.py")
        previous.require(b.ROOT==previous.ROOT and b.COMMIT==previous.build.COMMIT,
                         "different project root or revision")
        # These are private copies. Preserve the old P6.5/P6.7 validators'
        # own paths for templates, but use the P6.8 binary and launch recipe.
        previous.build = previous.p64.build = b
        return b,previous
    finally:
        sys.path[:] = path


build,p67 = dependencies()
p63,p64,stability = p67.p63,p67.p64,p67.stability
subcheck = load("secondary",build.P67/"subcheck.py")
opaque_check = load("opaque_check",build.P67/"opaque_check.py")
pair_check = load("pair",build.P67/"pair_check.py")
ROOT,require,match,fields = build.ROOT,p67.require,p67.match,stability.fields
read,digest = p67.read,p67.digest
LEVELS = (4,8,16,32,64)


def geometry(w,h,lo,hi,segments,compact,worker):
    """Same 8x8 groups as P6.7, now permitting up to 64 direct bands."""
    require(type(segments) is int and segments in (1,2,*LEVELS),"bad direct segments")
    job = p67.geometry(w,h,lo,hi,min(16,segments),compact,worker)
    if segments>16:
        y = job["groups_y"]
        n = min(y,segments)
        job.update(segments=segments,dispatches=n+int(job["sparse"]>0),
                   bands=",".join(f"{i*y//n}-{(i+1)*y//n}" for i in range(n)))
    return job


def settings(plan, report):
    a = plan["options"]
    env = plan["env"]
    require(all(type(a[k]) is bool for k in ("balance","bands","compact","opaque","soak","adaptive","direct"))
            and type(a["segments"]) is int and a["segments"] in (1,2,*LEVELS)
            and type(a["secondary"]) is int and a["secondary"] in subcheck.TARGETS
            and a["pace"] in ("native","legacy"),"invalid schedule, direct or bounce parameters")
    match(a,dual=True,upscale="off",fg=0,images=False,legacy=False)
    require(not a.get("fail_probe") and a.get("stale") is None and a["route"]!="play"
            and (not (a["soak"] or a.get("trial")) or a["interpolate"] and not a["frames"])
            and (not a["frames"] or not a["interpolate"]),"injection or incompatible audit")
    match(env,SB4_P67_PACE=a["pace"],SB4_P67_LOG="1",SB4_P68_BALANCE=str(int(a["balance"])),
          SB4_P68_BANDS=str(int(a["bands"])))
    require(not (a["balance"] or a["bands"]) or a["direct"] and a["adaptive"],
            "dynamic controllers require an adaptive direct launch")
    require(not a["bands"] or a["segments"] in LEVELS,"invalid starting band count")
    if a["direct"]:
        match(a,local_worker=True,rate=1)
        match(env,SB4_P67="1",SB4_P67_OPAQUE=str(int(a["opaque"])),SB4_P67_SEGMENTS=str(a["segments"]),
              SB4_P67_SECONDARY=str(a["secondary"]),SB4_P67_COMPACT=str(int(a["compact"])))
        if a["adaptive"]:
            match(a,early=True,transfer="both")
    else:
        match(a,segments=1,compact=False,early=False,adaptive=False,soak=False,secondary=1,opaque=False)
        require(not {"SB4_P67","SB4_P67_SEGMENTS","SB4_P67_SECONDARY","SB4_P67_COMPACT",
                     "SB4_P67_OPAQUE"}.intersection(env),"unexpected direct controls")
    require(not {"SB4_PT_SHADER","SB4_PT_SHADER_B","SB4_PT_CYCLE","SB4_PT_DEBUG"}.intersection(env),
            "unexpected shader override")
    require(plan["exe_sha256"]==plan["build"]["exe"] and report["requested"]==a
            and report["pace"]==a["pace"] and report["lighting"]==
            {k:a[k] for k in ("segments","compact","secondary","opaque")}
            and report["policy"]=={k:a[k] for k in ("balance","bands")},"policy or lighting mode differs")
    return a


def source_evidence(manifest):
    sources = p67.source_evidence(manifest)
    parent = read(build.PREVIOUS/"manifest.json")
    require(manifest["parent"]==build.PARENT_SHA==parent["exe"]
            and all(manifest[k]==parent[k] for k in ("pathtrace","direct_compact","opaque_bounce")),
            "unexpected P6.7 parent or compiled shader change")
    opaque_check.source_evidence(parent,build.PREVIOUS/"src")
    key = "crates/render/src/p3_bridge.rs"
    old = build.PREVIOUS/"src"/key
    new = build.TREE/key
    require(digest(old)==opaque_check.BRIDGE and digest(new)==manifest["sources"][key],
            "bridge code differs from build")
    # The only transport-side change is passing a read-only timestamp tuple
    # into the controller. Re-derive both source overlays on the pinned parent.
    balance = load("source_balance",HERE/"balance.py")
    bands = load("source_bands",HERE/"bands.py")
    trace = "crates/render/src/trace.rs"
    original = old.read_text(encoding="utf-8")
    generated = new.read_text(encoding="utf-8")
    require(generated==bands.bridge(balance.transform(original)) and
            (build.TREE/trace).read_text(encoding="utf-8")==
            bands.tracer((build.PREVIOUS/"src"/trace).read_text(encoding="utf-8")),
            "unexpected dispatcher or scheduling changes")
    marker = "// P4.4. This controller uses only samples retired"
    prefix = original.split(marker)[0]
    normalized = generated.split(marker)[0].replace(
        "total_overlap_us, gap,\n                (bounce[0],self.bits,self.period));",
        "total_overlap_us, gap);")
    require(prefix==normalized, "transport or fence logic changed")
    sources.update(parent=manifest["parent"],transport_prefix_sha256=hashlib.sha256(prefix.encode()).hexdigest())
    # Reuse the complete shader, compiler, entry point and routing verification.
    # Only the independently validated bridge file has a new whole-file hash.
    current = load("routing",build.P67/"opaque_check.py")
    current.BRIDGE = manifest["sources"][key]
    sources["opaque"] = current.source_evidence(manifest,build.TREE)
    return sources


class Bands:
    """Replay the two independent EMAs and shared history barrier."""
    def __init__(self, seed):
        require(seed in LEVELS,"invalid starting count")
        self.seed = seed
        self.since = 0
        self.times = {}
        self.samples = self.changes = 0

    def advance(self, policy, decision):
        n,source = policy["trace_frame"],policy["feedback"]
        if policy["reset"]:
            self.counts = [self.seed,self.seed]
            self.ema = [None,None]
            self.direction = [0,0]
            self.streak = [0,0]
            self.since,self.consumed = n,0
        require(self.since and n>=self.since, "missing initial band reset")
        self.times = {k:v for k,v in self.times.items() if k[0]>=max(n-12,self.since)}
        pair = [self.times.get((source,r),0.) for r in (0,1)]
        used = (not policy["audit"] and source>=self.since and source>self.consumed
                and 1<=n-source<=12 and all(0<t<100000 for t in pair))
        if used:
            self.samples += 1
            self.consumed = source
            old = self.counts.copy()
            primary = (175 if old[0]<=8 else 90, 60 if old[0]<=16 else 35, 4)
            for role,(up,down,minimum) in enumerate((primary,(260,90,min(8,self.seed)))):
                previous = self.ema[role]
                avg = pair[role] if previous is None else previous+.25*(pair[role]-previous)
                self.ema[role] = avg
                target = old[role]
                sign = 1 if avg>up*target else -1 if avg<down*target else 0
                streak = self.streak[role]
                self.streak[role] = streak+sign if sign*streak>0 else sign
                dwell = 24 if sign*self.direction[role]<0 else 12
                if abs(self.streak[role])>=4 and n-self.since>=dwell:
                    value = min(64,target*2) if sign>0 else max(minimum,target//2)
                    if value!=target:
                        self.direction[role] = sign
                        self.counts[role] = value
            if old!=self.counts:
                self.changes += 1
                self.ema,self.streak,self.since = [None,None],[0,0],n
        match(decision,trace_frame=n,game_frame=policy["game_frame"],reset=policy["reset"],
              primary=self.counts[0],worker=self.counts[1],feedback=source,used=int(used))
        p64.close(decision,primary_us=pair[0] if used else 0.,worker_us=pair[1] if used else 0.)
        return tuple(self.counts)


def direct_time(row, timing):
    bits,period = row["bits"],float(row["period_ns"])
    require(type(bits) is int and 36<=bits<=64 and 0<period<=1e6 and period==float(timing["period_ns"]),
            "wrong direct clock")
    match(row,**{k:timing[k] for k in ("trace_frame","game_frame","worker","slot","bits")})
    a,b = row["tick0"],row["tick1"]
    modulus = 1<<bits
    require(0<=a<modulus and 0<=b<modulus, "out-of-range direct tick")
    us = (b-a)%modulus*period/1000
    after = (timing["tick0"]-b)%modulus*period/1000
    require(0<us<1e7 and 0<=after<1e7, "invalid direct or inverted bounce boundary")
    p64.close(row,direct_us=us)
    return us


def direct(lines, opts):
    """Check policy order, per-device bands, retired direct clocks and live ownership."""
    dynamic,fast = opts["bands"],opts["balance"]
    state = Bands(opts["segments"]) if dynamic else None
    traces = refs = 0
    history,totals = Counter(),[Counter(),Counter()]
    frame,retiring = {},{}
    selected = set(opts["frames"] or ())
    for line in lines:
        if line.startswith(("[p67-error]", "[p66-error]", "[p66-probe]", "[p66-pace]", "[p68-error]")):
            raise ValueError(f"diagnostic or failed launch: {line[:100]}")
        if not line.startswith(("[p67-direct] ","[p3-bridge] ","[p3-dispatch] ","[p64-plan] ",
                                "[p68-","[p3-timing] ")):
            continue
        tag = line.partition(" ")[0][1:-1]
        r = fields(line)
        n = r["trace_frame"]
        role = r.get("worker")
        if tag in ("p68-direct","p3-timing"):
            if not dynamic:
                require(tag=="p3-timing","unexpected dynamic timer")
                continue
            key = n,role
            require(key in retiring and tag not in retiring[key], f"orphan or duplicate direct timing {key}")
            pair = retiring[key]
            match(r,slot=pair["slot"],game_frame=pair["game_frame"])
            pair[tag] = r
            if "p68-direct" in pair and "p3-timing" in pair:
                us = direct_time(pair["p68-direct"],pair["p3-timing"])
                if pair["game_frame"] not in selected:
                    state.times[key] = us
                del retiring[key]
            continue
        require(n==traces+1, f"misordered plan or direct job {n}")
        if tag=="p64-plan":
            require(opts["adaptive"] and not frame, f"unexpected plan {n}")
            frame["policy"] = r
        elif tag in ("p68-balance","p68-plan"):
            require("policy" in frame and tag not in frame and 1 not in frame, f"late or duplicate {tag} {n}")
            match(r,game_frame=frame["policy"]["game_frame"],feedback=frame["policy"]["feedback"])
            if tag=="p68-balance":
                require(fast, "unrequested fast controller")
                match(r,percent=frame["policy"]["percent"],step=frame["policy"]["step"])
            else:
                require(dynamic and ("p68-balance" in frame)==fast, "unexpected or premature band plan")
                frame["counts"] = state.advance(frame["policy"],r)
            frame[tag] = r
        elif tag=="p67-direct":
            require((role==1 and 1 not in frame or role==0 and "submitted" in frame and 0 not in frame)
                    and ("p68-plan" in frame)==dynamic and ("p68-balance" in frame)==fast
                    and ("policy" in frame)==opts["adaptive"],f"missing decision or duplicate job {n}")
            frame[role] = r
        elif tag=="p3-bridge":
            require(0 in frame and "b" not in frame, f"misordered bridge {n}")
            frame["b"] = r
        elif tag=="p3-dispatch" and role==1:
            require(1 in frame and "submitted" not in frame, f"worker dispatch order {n}")
            frame["submitted"] = True
        elif tag=="p3-dispatch" and role==0:
            require("b" in frame, f"missing bridge {n}")
            b = frame["b"]
            w,h,split = b["width"],b["height"],b["split"]
            lo,hi = (0,split) if opts["flip"] else (split,h)
            audit = int(b["game_frame"] in selected)
            match(b,width=opts["width"],reverse=int(opts["flip"]),rate=1,bytes=w*(hi-lo)*24)
            counts = frame.get("counts",(opts["segments"],)*2)
            history[f"{counts[0]}/{counts[1]}"] += 1
            for role,key in enumerate(("primary_f","worker_f")):
                expected = geometry(w,h,lo,hi,counts[role],opts["compact"],role)
                match(frame[role],game_frame=b["game_frame"],slot=b[key],audit=audit,
                      reference=audit*(1-role),**expected)
                totals[role].update({k:expected[k] for k in ("dense","sparse","dispatches")})
                if dynamic:
                    retiring[n,role] = dict(slot=b[key],game_frame=b["game_frame"])
            require(len(retiring)<=32, "direct timing backlog")
            traces += 1
            refs += audit
            frame.clear()
        else:
            raise ValueError(f"unexpected schedule event [{tag}]")
    require(traces and not frame and not retiring, "incomplete direct dispatches or timestamps")
    return dict(traces=traces,references=refs,segments=opts["segments"],compact=opts["compact"],
                primary=dict(totals[0]),worker=dict(totals[1]),band_histogram=dict(history),
                band_changes=state.changes if dynamic else 0,band_feedback=state.samples if dynamic else 0)


class FastReplay:
    """Only substitute the fast step function. Sample eligibility, reset,
    retirement, raw tick and P6.4 error checks still run in both old readers.
    """
    def __init__(self, path, flip):
        self.flip = int(flip)
        self.streak = self.direction = 0
        self.events = self.records(path)
        self.feedback = self.idle = self.changes = 0

    def records(self,path):
        model = load("balance",HERE/"balance.py").Balance
        data = {tag:{} for tag in ("p3-timing","p41-dma","p63-early")}
        policy = previous = None
        with path.open(encoding="utf-8",errors="replace") as log:
            for line in log:
                if not line.startswith(("[p64-plan] ","[p68-balance] ","[p3-timing] ",
                                        "[p41-dma] ","[p63-early] ")):
                    continue
                tag = line.partition(" ")[0][1:-1]
                r = fields(line)
                n = r["trace_frame"]
                if tag in data:
                    data[tag][n,r["worker"]] = r
                elif tag=="p64-plan":
                    require(previous is None, "missing fast decision")
                    previous = r
                    if r["reset"]:
                        policy = model()
                        self.streak = self.direction = 0
                    for table in data.values():
                        table.pop((n-13,0),None)
                        table.pop((n-13,1),None)
                else:
                    require(previous is not None and policy is not None, f"orphan fast decision {n}")
                    match(r,trace_frame=previous["trace_frame"],game_frame=previous["game_frame"],
                          feedback=previous["feedback"],flip=self.flip)
                    if r["feedback"]:
                        yield policy,previous,r,data
                    else:
                        policy.verify_idle(previous,r)
                        match(r,streak=self.streak,direction=self.direction)
                        self.idle += 1
                    previous = None
            require(previous is None,"missing final fast decision")

    def step(self,base,filtered,percent,error,streak,direction,age):
        sample = next(self.events,None)
        require(sample is not None,"missing fast feedback")
        policy,info,row,data = sample
        require((streak,direction)==(self.streak,self.direction),"balance history mismatch")
        result = policy.step(base,filtered,percent,error,streak,direction,age,info,row,data)
        self.streak,self.direction = result[2:]
        self.feedback += 1
        self.changes += int(result[1]!=percent)
        return result


@contextmanager
def controller(path, opts):
    if not opts["balance"]:
        yield None
        return
    engine = FastReplay(path,opts["flip"])
    old = p64.step
    p64.step = engine.step
    try:
        yield engine
        require(next(engine.events,None) is None,"unused fast feedback")
    finally:
        engine.events.close()
        p64.step = old


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    signature = {f:(folder/f).stat().st_mtime_ns for f in stability.FILES}
    plan, report = (read(folder/f) for f in ("plan.json","report.json"))
    opts = settings(plan,report)
    p67.verify_recipe(folder,plan,report)
    sources = source_evidence(plan["build"])
    path = folder/"game.log"
    with path.open(encoding="utf-8",errors="replace") as stream:
        if opts["direct"]:
            schedule = direct(stream,opts)
        else:
            require(not any(line.startswith(("[p67-direct]","[p67-error]","[p66-probe]","[p68-")) for line in stream),
                    "unexpected direct job or P6.8 controller in control")
            schedule = dict(segments=1,compact=False,enabled=False)
    pacing = p67.verify_pace(folder,opts)
    require(pacing["policy"]==report["pace_events"],"recorded pacing counters differ")
    with controller(path,opts) as engine:
        if opts["soak"]:
            result = p67.soak_result(stability.evaluate(name,180),schedule)
            result["schema"] = "faceship.p68.stability.v1"
            require(pacing["first_180_seconds"]["start_us"]==
                    result["statistics"]["first_180_seconds"]["present"]["start_us"],
                    "inconsistent clean timing epoch")
        else:
            result = p64.evaluate(name)
            if opts["direct"]:
                result.update(schema="faceship.p68.live.v1",image_check=p67.verify_images(result,schedule))
            else:
                schedule["traces"]=result["summary"]["traces"]
                result.update(schema="faceship.p68.control.v1",image_check=dict(pairs=0,seam=None))
    if engine:
        require(engine.feedback+engine.idle==schedule["traces"],"incomplete balance records")
        schedule["balance"] = dict(feedback=engine.feedback,idle=engine.idle,changes=engine.changes)
    if opts["direct"]:
        schedule["secondary"] = subcheck.evaluate(name)
        with path.open(encoding="utf-8",errors="replace") as log:
            opaque = opaque_check.verify(log,opts)
        require(schedule["secondary"]["traces"]==opaque["traces"]==schedule["traces"] and
                opaque["references"]==schedule["references"] and
                report["early_samples"]==2*opaque["early_packets"],"variant coverage differs")
        schedule["opaque"] = dict(opaque,source=sources["opaque"])
    require(bool(opts.get("pair"))==(plan["env"].get("SB4_P67_PAIR")=="1"),"pairing request differs")
    pairing = pair_check.evaluate(path,opts,report)
    require(all((folder/f).stat().st_mtime_ns==stamp for f,stamp in signature.items()),
            "run files changed during replay")
    return dict(result,lighting=schedule,reference=sources,pace=pacing,pairing=pairing,policy=report["policy"])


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
        out = ROOT/"runs"/name/("stability.json" if soak else "p68-check.json")
        print(name,"diagnostic" if args.diagnostic else "PASS" if result["passed"] else "FAIL",
              "traces",result["lighting"]["traces"],result["policy"],
              "bands",result["lighting"].get("band_histogram"))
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
