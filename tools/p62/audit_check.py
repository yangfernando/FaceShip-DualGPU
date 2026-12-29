"""Recheck sparse full-vs-merged P6.2 evidence. No GPU or game process is used."""
import argparse
import hashlib
import json
import math
import re
import struct
import sys
from pathlib import Path

from audit import PLANES, ROOT

sys.path.insert(0, str(ROOT / "build/p2/python"))
import numpy as np


DEVICES = [("01:00.0", "d0f51a41a2a7e01d0adb68bdf0545829"),
           ("03:00.0", "add2d63fe1730773e0da7805d10d706e")]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(file):
    return json.loads(file.read_text(encoding="utf-8-sig"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def records(text, tag, keys=("trace_frame",)):
    found = {}
    for line in text.splitlines():
        if not line.startswith(f"[{tag}] "):
            continue
        fields = {}
        for token in line.split()[1:]:
            key, eq, value = token.partition("=")
            require(eq and key not in fields and value, f"invalid [{tag}] entry")
            fields[key] = int(value) if value.isascii() and value.isdigit() else value
        key = tuple(fields[k] for k in keys)
        require(key not in found, f"duplicate [{tag}] {key}")
        found[key] = fields
    return found


def match(row, **expected):
    for key,value in expected.items():
        require(row.get(key) == value and type(row[key]) is type(value),
                f"trace {row.get('trace_frame')} expected {key}={value}, got {row.get(key)}")


def trace_rows(log, opts):
    bridge = records(log,"p3-bridge")
    transfer = records(log,"p62-transfer")
    jobs = records(log,"p62-work",("trace_frame","worker"))
    dispatch = records(log,"p3-dispatch",("trace_frame","worker"))
    bands = records(log,"p3-segment",("trace_frame","index"))
    dma = records(log,"p41-dma",("trace_frame","worker"))
    plans = records(log,"p44-plan")
    require(len(bridge) >= 4 and list(bridge)==[(n,) for n in range(1,len(bridge)+1)], "trace gap or no ring wrap")
    require(transfer.keys()==bridge.keys() and len(jobs)==len(bridge)*2 and
            jobs.keys()==dispatch.keys()==dma.keys(), "missing or extra direct, transfer, DMA or dispatch jobs")
    require(plans.keys()==bridge.keys() if opts["adaptive"] else not plans, "adaptive plan coverage")
    cards = DEVICES[::-1] if opts["reverse"] else DEVICES
    requested = set(opts["frames"] or [])
    selected = {}
    total = segment_count = 0
    for (serial,),row in bridge.items():
        w,h,game = row["width"],row["height"],row["game_frame"]
        require(w==opts["width"] and 2<=h<=math.ceil(w*9/16*528/456), f"invalid active extent at {serial}")
        ratio = plans[serial,]["percent"] if plans else opts["split"]
        require(1<=ratio<=99, "invalid split percent")
        cut = min(h-1,max(1,h*ratio//100))
        if plans:
            match(plans[serial,],game_frame=game,width=w,height=h,split_y=cut,base=opts["split"])
        top, bottom = (0,cut), (cut,h)
        regions = [bottom,top] if opts["flip"] else [top,bottom]
        lo,hi = regions[1]
        amount = w*(hi-lo)
        count = min(4,hi-lo)
        slots = [row["primary_f"],row["worker_f"]]
        tagged = int(game in requested)
        budget = dict(game_frame=game,paths=opts["paths"],bounces=opts["bounces"],rate=1,phase=0)
        match(row,**budget,slot=(serial-1)%3,split=cut,reverse=int(opts["flip"]),segments=count,bytes=24*amount)
        match(transfer[serial,],game_frame=game,slot=row["slot"],primary_f=slots[0],worker_f=slots[1],
              lo=lo,hi=hi,width=w,height=h,segments=count,planes=3,direct_bytes=8*amount,
              bounce_bytes=16*amount,bytes=24*amount)
        for role,(start,end) in enumerate(regions):
            require(0<=slots[role]<3, "invalid frame slot")
            match(jobs[serial,role],game_frame=game,lo=start,hi=end,width=w,rows=h,
                  direct_pixels=w*(end-start),transferred=amount,bytes=24*amount,audit=tagged)
            match(dispatch[serial,role],**budget,trace_width=w,trace_height=h,slot=slots[role],
                  pci=cards[role][0],master_lo=regions[0][0],master_hi=regions[0][1],worker_lo=lo,
                  worker_hi=hi,split_y=cut,audit=tagged,full=tagged if not role else 0,
                  dispatches=count if role else 1,flip=int(opts["flip"]))
            match(dma[serial,role],game_frame=game,slot=slots[role],pci=cards[role][0],segments=count,bytes=24*amount)
        for i in range(count):
            match(bands[serial,i],game_frame=game,slot=slots[1],lo=lo+(hi-lo)*i//count,hi=lo+(hi-lo)*(i+1)//count)
        total += amount
        segment_count += count
        if tagged:
            selected[serial] = dict(row,lo=lo,hi=hi)
    require(len(bands)==segment_count and requested and {r["game_frame"] for r in selected.values()}==requested,
            "missing requested trace or extra band")
    return selected, dict(traces=len(bridge),audited=len(selected),segments=segment_count,
                          direct_bytes=total*8,bounce_bytes=total*16,bytes=total*24)


def compare_images(a,b,w,h,cut,lo,hi):
    """Bit-exact half-float comparison with per-owner and 32-row seam counts."""
    for file in (a,b):
        require(file.stat().st_size==w*h*8, f"truncated or padded plane {file.name}")
    full,merged = (np.memmap(file,dtype="<u2",mode="r",shape=(h,w,4)) for file in (a,b))
    changed = remote = seam = 0
    peak = squared = 0.0
    first = None
    hashes = [hashlib.sha256(), hashlib.sha256()]
    for start in range(0,h,128):
        x,y = full[start:start+128],merged[start:start+128]
        for index,data in enumerate((x,y)):
            require(not np.any((data & 0x7c00)==0x7c00),f"nonfinite output {a.name} at row {start}")
            require(not np.any(np.all(data==0xfbff,axis=2)),f"sentinel left in {a.name} at row {start}")
            hashes[index].update(data)
        if np.array_equal(x,y):
            continue
        mask = np.any(x != y,axis=2)
        if first is None:
            pos = int(np.argmax(mask))
            first = [pos%w,start+pos//w]
        changed += int(mask.sum())
        remote += int(mask[max(0,lo-start):max(0,hi-start)].sum())
        seam += int(mask[max(0,cut-16-start):max(0,cut+16-start)].sum())
        diff = x.view("<f2").astype("f4")-y.view("<f2").astype("f4")
        peak = max(peak,float(np.abs(diff).max()))
        squared += float(np.sum(diff**2,dtype="f8"))
    return dict(changed=changed,worker_rows_changed=remote,primary_rows_changed=changed-remote,
                seam=seam,first=first,max_abs=peak,rmse=math.sqrt(squared/(w*h*4)),
                full_sha256=hashes[0].hexdigest(),split_sha256=hashes[1].hexdigest())


def sample(path, opts, row, readback, counts, local):
    m = read(path)
    game,serial = row["game_frame"],row["trace_frame"]
    w,h,lo,hi,cut = (row[k] for k in ("width","height","lo","hi","split"))
    pci,uuid = DEVICES[int(opts["reverse"])]
    require(path.name==f"primary-g{game}-t{serial}.json", "unexpected filename")
    match(m,schema="faceship.p2.v1",role="primary",game_frame=game,trace_frame=serial,
          width=w,rows=h,trace_width=w,trace_height=h,split_y=cut,slot=row["primary_f"],
          resources=row["resources"],pci=pci,uuid=uuid,paths=opts["paths"],bounces=opts["bounces"],
          phase=0,rate=1,record_bytes=172)
    match(readback,game_frame=game,slot=row["primary_f"],width=w,rows=h,planes=5,bytes=w*h*80)
    n = m["records"]
    require(n>0 and len(m["parts"])==6 and sum(m["parts"])==n, "invalid draw counts")
    def file(name):
        return path.with_suffix("."+name+".bin")
    sizes = dict(constants=128,openness=32,met=w*h*20,records=172*n,emits=32*n,gathered=36*n+4)
    for name,length in sizes.items():
        require(file(name).stat().st_size==length, f"truncated {name}")
    words = struct.unpack("<32I",file("constants").read_bytes())
    require([words[i] for i in (10,11,12,13,15,23,25,26)] ==
            [w,h,serial,opts["bounces"],n,opts["paths"],1,0], "invalid reference constants")
    met = np.memmap(file("met"),mode="r",dtype="<u4",shape=(h,w,5))
    rgba = file("full_direct")
    require(rgba.stat().st_size==w*h*8, "truncated direct reference")
    alpha = np.memmap(rgba,mode="r",dtype="<u2",shape=(h,w,4))[:,:,3]
    hits = remote_hits = 0
    for start in range(0,h,128):
        identifiers = met[start:start+128,:,0]
        hit = identifiers!=0xffffffff
        require(not np.any(hit & (identifiers>=n)), "invalid first hit")
        require(np.array_equal(alpha[start:start+128],np.where(hit,0x3c00,0)), "direct alpha vs Met mismatch")
        hits += int(hit.sum())
        remote_hits += int(hit[max(0,lo-start):max(0,hi-start)].sum())
    primary,worker = counts
    for role,info in enumerate(counts):
        match(info,game_frame=game,written=w*((hi-lo) if role else h-(hi-lo)))
        require(0<=info["retained"]<=info["evaluated"] and 0<=info["skipped"]<=hits, "invalid GPU work counters")
    require(primary["skipped"]+primary["evaluated"]==hits and primary["skipped"]+primary["retained"]==remote_hits,
            "primary work does not cover the reference hits")
    require(worker["skipped"]==0 and worker["evaluated"]-worker["retained"]==remote_hits,
            "worker work does not cover the delegated hits")
    reference = struct.unpack("<8I",file("openness").read_bytes())
    for info in local:
        match(info,game_frame=game)
        require(tuple(map(int,info["openness"].split(",")))==reference, "openness changed during reference or partition")
    pairs = {name:compare_images(file("full_"+name),file("split_"+name),w,h,cut,lo,hi) for name in PLANES}
    light = not any(pairs[k]["changed"] for k in PLANES[:5])
    bounce = not any(pairs[k]["changed"] for k in PLANES[5:])
    match(m,direct_equal=light,full_split_equal=bounce)
    match(readback,equal=int(light))
    return dict(meta=m,images=pairs,passed=light and bounce,hits=hits,worker_hits=remote_hits,
                counters=counts,openness=list(reference),hashes={k:digest(file(k)) for k in sizes})


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name), "invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    plan,report = (read(folder/f) for f in ("plan.json","report.json"))
    opts = plan["options"]
    require(opts["direct"] and opts["rate"]==1 and opts["upscale"]=="off" and not opts["fg"]
            and opts["route"]!="play" and opts["frames"], "need a native full-density P6.2 --frames run")
    require(plan["dual"] and not plan["fallback"] and plan["env"]["SB4_P62"]=="1"
            and plan["exe_sha256"]==plan["build"]["exe"], "invalid launch")
    log = (folder/"game.log").read_text(encoding="utf-8",errors="replace")
    require(not any(t in log for t in ("[p3-error]", "[p41-error]", "[p62-error]", "[crash]", "[p3-inject]",
            "[p2-split-error]", "[p2-error]", "[local-error]", "[p2-readback] write failed",
            "path tracing is off", "device lost", "VK_ERROR_DEVICE_LOST")), "render or capture failure")
    require(report["exit_code"]==2 and "stopping after the requested time" in log.splitlines(), "incomplete run")
    for role,(pci,uid) in enumerate(DEVICES[::-1] if opts["reverse"] else DEVICES):
        require(f"[p2-device] worker={str(bool(role)).lower()} pci={pci} uuid={uid} " in log and
                f"reason=normal role={('primary','worker')[role]} pci={pci} drained=true" in log,"device or shutdown mismatch")
    selected, summary = trace_rows(log,opts)
    reads = records(log,"p62-readback")
    counts = records(log,"p62-count",("trace_frame","worker"))
    local = records(log,"p4-local-audit",("trace_frame","worker"))
    require(set(reads)=={(s,) for s in selected} and set(counts)==set(local)==
            {(s,role) for s in selected for role in (0,1)}, "missing or extra GPU readbacks or counters")
    paths = {f"primary-g{row['game_frame']}-t{s}.json" for s,row in selected.items()}
    require(paths=={f.name for f in (folder/"p2").glob("*.json")}, "missing or extra sample metadata")
    samples = []
    for serial,row in selected.items():
        path=folder/"p2"/f"primary-g{row['game_frame']}-t{serial}.json"
        samples.append(sample(path,opts,row,reads[serial,],[counts[serial,r] for r in (0,1)],
                              [local[serial,r] for r in (0,1)]))
    return dict(schema="faceship.p62.audit.v1",id=name,passed=bool(report["passed"] and report.get("direct")
                and all(s["passed"] for s in samples)),exe=plan["exe_sha256"],summary=summary,
                log_sha256=digest(folder/"game.log"),samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    args = parser.parse_args()
    try:
        for name in args.ids:
            result = evaluate(name)
            path = ROOT/"runs"/name/"p62-check.json"
            if path.exists():
                require(read(path)==result,"saved result differs")
            else:
                with path.open("x",encoding="utf-8") as file:
                    json.dump(result,file,allow_nan=False,indent=2)
            print(name,result["summary"])
            for s in result["samples"]:
                print("frame",s["meta"]["game_frame"],"hits",s["hits"],"worker hits",s["worker_hits"],
                      "skipped",s["counters"][0]["skipped"],"differences",{k:v["changed"] for k,v in s["images"].items()})
            require(result["passed"],"launch or image mismatch")
    except (OSError,ValueError,TypeError,KeyError,IndexError) as error:
        sys.exit(f"FAIL: {error}")
