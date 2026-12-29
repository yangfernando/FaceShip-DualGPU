"""Verify P6.10 packet bytes, sampled lossless images and P6.8 timing/ownership offline.

python -B tools/p610/check.py [--check | --diagnostic] ID ...
verify_wire(scope, enabled) also supports a single frozen benchmark stage,
including all its warmup submissions.
"""
import argparse
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import struct
import sys

HERE = Path(__file__).resolve().parent


def load(name, file):
    spec = importlib.util.spec_from_file_location("_p610_check_"+name,file)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def dependencies():
    paths = sys.path.copy()
    try:
        b = load("build",HERE/"build.py")
        base = load("p68",b.P68/"check.py")
        base.require(b.ROOT==base.ROOT and b.COMMIT==base.build.COMMIT,
                     "incompatible P6.8 base")
        return b,base
    finally:
        sys.path[:] = paths


build,p68 = dependencies()
p67,p64,p63 = p68.p67,p68.p64,p68.p63
geometry,Bands,direct_time = p68.geometry,p68.Bands,p68.direct_time
subcheck,opaque_check = p68.subcheck,p68.opaque_check
read,digest,require,match = p68.read,p68.digest,p68.require,p68.match
ROOT,np = build.ROOT,p63.audit.np
WIRE_KEYS = set("trace_frame game_frame band lo hi width count raw bytes".split())


def packet_size(pixels,count,hybrid=False):
    require(type(hybrid) is bool and type(pixels) is int and pixels>0 and type(count) is int
            and (pixels if hybrid else 0)<=count<=min(2*pixels,0xffffffff),
            "impossible packet population")
    return 8+16*((pixels+31)//32)+8*count


def encoded_counts(around,specular,hybrid=False):
    """Operate on little-endian packed RGBA16F bits, never numerical half values."""
    a = np.frombuffer(around,dtype="<u8")
    s = np.frombuffer(specular,dtype="<u8")
    require(type(hybrid) is bool and len(a)==len(s) and len(a)>0,"mismatched image bands or mode")
    # RGB must be all positive-zero bit patterns and the two alphas identical.
    # Comparing all 64 bits against the alpha-only value also preserves -0.
    # Hybrid keeps every around word, including zero, in a dense DMA plane.
    retained = len(a) if hybrid else int(np.count_nonzero(a))
    return retained, int(np.count_nonzero(s != (a & np.uint64(0xffff000000000000))))


def frames(scope, enabled, with_direct=True, hybrid=False):
    """Bind the preceding packets to each bridge, never to a frame number alone."""
    stream = io.StringIO(scope) if isinstance(scope,str) else scope
    packets = []
    last = None
    for line in stream:
        if line.startswith("[p610-error]"):
            raise ValueError(f"codec failure: {line[:160]}")
        if line.startswith("[p610-wire]"):
            require(enabled and line.startswith("[p610-wire] "),"unexpected wire record")
            r = subcheck.fields(line)
            require(r.keys()==WIRE_KEYS and all(type(v) is int for v in r.values()),
                    "invalid wire fields")
            require(len(packets)<4 and r["band"]==len(packets),"duplicate, missing or unordered packet")
            packets.append(r)
        elif line.startswith("[p3-bridge] "):
            b = subcheck.fields(line)
            serial,game,w,h,cut,flip,k = (b[key] for key in
                    ("trace_frame","game_frame","width","height","split","reverse","segments"))
            require(serial>0 and game>0 and (last is None or serial==last+1),
                    f"missing or repeated transfer serial {serial}")
            require(0<w<=65535 and 0<cut<h<=65535 and flip in (0,1),"invalid worker extent")
            lo,hi = (0,cut) if flip else (cut,h)
            pixels = w*(hi-lo)
            require(k==min(4,hi-lo) and b["bytes"]==pixels*(24 if with_direct else 16),
                    "unexpected logical transfer geometry")
            require(len(packets)==(k if enabled else 0),f"incomplete transfer at trace {serial}")
            for i,r in enumerate(packets):
                a = lo+(hi-lo)*i//k
                z = lo+(hi-lo)*(i+1)//k
                n = (z-a)*w
                match(r,trace_frame=serial,game_frame=game,band=i,width=w,lo=a,hi=z,
                      raw=n*16,bytes=packet_size(n,r["count"],hybrid))
            yield b,packets
            last,packets = serial,[]
    require(not packets,"packets without a consuming bridge")


def verify_wire(scope, enabled, *, hybrid=False, samples=None, with_direct=True):
    """Sum per-frame bytes once, including the unchanged direct RGBA16F plane."""
    require(type(enabled) is bool and type(hybrid) is bool and (enabled or not hybrid)
            and type(with_direct) is bool and (with_direct or not enabled),
            "compression requires dual direct lighting")
    raw = wire = count = traces = packets = direct = headers = 0
    minimum = maximum = None
    bands = [0]*4
    for b,parts in frames(scope,enabled,with_direct=with_direct,hybrid=hybrid):
        logical = b["bytes"]
        lighting = logical//3 if with_direct else 0
        actual = lighting+sum(r["bytes"] for r in parts) if enabled else logical
        require(not enabled or sum(r["raw"] for r in parts)==logical-lighting,
                "packet intervals do not cover the logical bounce data")
        raw += logical
        wire += actual
        direct += lighting
        traces += 1
        packets += b["segments"]
        count += sum(r["count"] for r in parts)
        headers += sum(r["bytes"]-8*r["count"] for r in parts)
        lo,hi = (0,b["split"]) if b["reverse"] else (b["split"],b["height"])
        for i,(start,stop) in enumerate(subcheck.packets(lo,hi,b["segments"])):
            bands[i] += parts[i]["bytes"] if enabled else (stop-start)*b["width"]*16
        ratio = actual/logical
        minimum = min(minimum,ratio) if minimum is not None else ratio
        maximum = max(maximum,ratio) if maximum is not None else ratio
        if samples is not None:
            samples(b,parts)
    require(not enabled or traces>0,"enabled compression has no wire evidence")
    result = dict(enabled=enabled,traces=traces,packets=packets,raw_bytes=raw,wire_bytes=wire,
                ratio=wire/raw if raw else None,direct_bytes=direct,bounce_raw_bytes=raw-direct,
                bounce_wire_bytes=wire-direct,retained_values=count if enabled else None,
                header_and_masks_bytes=headers,min_trace_ratio=minimum,max_trace_ratio=maximum,
                saved_bytes=raw-wire,band_bytes=bands)
    if hybrid:
        result.update(hybrid=True,around_bytes=direct,specular_bytes=8*count-direct)
    return result


def audit_packet_counts(folder,sample,b,parts,hybrid=False):
    """Recount the actual merged worker rows, whose raw bytes P6.8 already
    compares with the independently dispatched full-frame reference.
    """
    m = sample["meta"]
    n,g = b["trace_frame"],b["game_frame"]
    w,h = b["width"],b["height"]
    match(m,game_frame=g,trace_frame=n,role="primary",trace_width=w,trace_height=h,split_y=b["split"],
          slot=b["primary_f"],resources=b["resources"],full_split_equal=True,direct_equal=True)
    base = folder/"p2"/f"primary-g{g}-t{n}"
    planes = []
    for label in ("around","specular"):
        path = base.with_suffix(f".split_{label}.bin")
        pair = sample["images"][label]
        require(path.stat().st_size==w*h*8 and pair["changed"]==pair["seam"]==0 and
                digest(path)==pair["split_sha256"]==pair["full_sha256"],"changed or truncated raw plane")
        planes.append(np.memmap(path,dtype="<u8",mode="r",shape=(h,w)))
    details = []
    for pkt in parts:
        lo,hi = pkt["lo"],pkt["hi"]
        ca = cs = 0
        for start in range(lo,hi,128):
            stop = min(hi,start+128)
            a,s = encoded_counts(planes[0][start:stop],planes[1][start:stop],hybrid)
            ca += a
            cs += s
        actual = packet_size(w*(hi-lo),ca+cs,hybrid)
        match(pkt,count=ca+cs,bytes=actual)
        details.append(dict(band=pkt["band"],lo=lo,hi=hi,around=ca,specular=cs,
                            count=ca+cs,raw=pkt["raw"],bytes=actual))
    return dict(trace_frame=n,game_frame=g,packets=details)


def bandwidth(folder, wire, early):
    """Only the primary has a copy-time interval covering the packed data.
    The producer writes through storage and its DMA marker covers the count.
    """
    # Query pools retire by renderer slot and the final drain may not be
    # chronological. Test membership/uniqueness rather than completion order.
    dma,direct = set(),set()
    part_us = direct_us = 0.
    by_band = [0.]*4
    logical_count = 0
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as stream:
        for line in stream:
            if not line.startswith(("[p41-dma] ","[p63-early] ")):
                continue
            r = subcheck.fields(line)
            if r["worker"]:
                continue
            n = r["trace_frame"]
            require(1<=n<=wire["traces"],"unknown primary transfer")
            if line.startswith("[p63-early] "):
                require(early and n not in direct,"unpaired primary direct timing")
                direct.add(n)
                direct_us += float(r["direct_us"])
                continue
            require(n not in dma,"duplicate primary read timing")
            dma.add(n)
            ticks = list(map(int,r["copy_ticks"].split(",")))
            bits,period = r["bits"],float(r["period_ns"])
            require(36<=bits<=64 and 0<period<=1e6 and 2*r["segments"]==len(ticks),
                    "invalid primary packet clock")
            durations = [(z-a)%(1<<bits)*period/1000 for a,z in zip(ticks[::2],ticks[1::2])]
            require(abs(sum(durations)-float(r["copy_us"]))<1e-5,"incorrect primary copy duration")
            logical_count += len(durations)
            part_us += sum(durations)
            for i,t in enumerate(durations):
                by_band[i] += t
    require(len(dma)==wire["traces"] and len(direct)==int(early)*wire["traces"]
            and logical_count==wire["packets"] and part_us>0 and (not early or direct_us>0),
            "incomplete primary time coverage")
    total = direct_us+part_us
    result = dict(primary_copy_us=total,primary_copy_GB_s=wire["wire_bytes"]/(1000*total),
                  logical_GB_s=wire["raw_bytes"]/(1000*total),
                  scope="Primary DMA copy intervals only. Excludes encode/decode and gaps. "
                        "Not physical PCIe traffic or a full-frame rate.")
    if early:
        result.update(direct_us=direct_us,bounce_us=part_us,band_copy_us=by_band,
                      band_GB_s=[n/(1000*t) if t else None for n,t in zip(wire["band_bytes"],by_band)],
                      bounce_GB_s=wire["bounce_wire_bytes"]/(1000*part_us),
                      direct_GB_s=wire["direct_bytes"]/(1000*direct_us))
    return result


def codec_entries(data):
    require(len(data)>=20 and len(data)%4==0 and data[:4]==b"\x03\x02\x23\x07","invalid SPIR-V")
    offset,names = 20,[]
    while offset<len(data):
        opcode,size = struct.unpack_from("<HH",data,offset)
        end = offset+4*size
        require(size>0 and end<=len(data),"malformed codec instruction")
        if opcode==15:
            require(size>=4 and struct.unpack_from("<I",data,offset+4)[0]==5,"expected compute entry")
            name,zero,_ = data[offset+12:end].partition(b"\x00")
            require(zero,"unterminated entry")
            names.append(name.decode("utf-8"))
        offset=end
    require(sorted(names)==["p610_decode","p610_encode"],"unexpected codec entries")
    return sorted(names)


def source_evidence(manifest):
    previous = read(build.PREVIOUS/"manifest.json")
    require(manifest["parent"]==build.PARENT_SHA==previous["exe"] and manifest["stable_emitters"] is True
            and manifest["commit"]==build.COMMIT and manifest==read(build.BUILD/"manifest.json")
            and manifest["exe"]==digest(build.EXE),"different binary, upstream or P6.8 parent")
    proof = p68.source_evidence(previous)
    shader = "crates/render/shaders/p610.wgsl"
    compiler = "tools/shaders/src/main.rs"
    renderer = "crates/render/src/renderer.rs"
    bridge = "crates/render/src/p3_bridge.rs"
    src,parent = build.TREE,build.PREVIOUS/"src"
    files = manifest["sources"]
    require(set(files)==set(previous["sources"])|{shader},"unexpected generated files")
    for key,value in files.items():
        require(build.TREE.resolve() in (src/key).resolve().parents and digest(src/key)==value,
                f"changed generated file {key}")
        if key not in (shader,compiler,renderer,bridge):
            require(value==previous["sources"][key],f"unexpected change outside transport: {key}")
    for key in ("pathtrace","direct_compact","opaque_bounce"):
        require(digest(src/f"crates/render/shaders/{key}.spv")==manifest[key]==previous[key],
                f"changed rendering shader {key}")
    for name in ("codec.rs","codec.wgsl","codec.py","resources.rs","transport.py","transport.rs","mode.py"):
        require(digest(HERE/name)==manifest["tools"]["tools/p610/"+name],f"generator changed: {name}")
    transport = load("transport",HERE/"transport.py")
    expected = transport.transform((parent/bridge).read_text(encoding="utf-8"))
    for name in ("codec.rs","resources.rs"):
        expected += "\n"+(HERE/name).read_text(encoding="utf-8-sig")+"\n"
    require(expected==(src/bridge).read_text(encoding="utf-8"),"transport differs from generated bridge")
    rule = '"sky_albedo", "clear", "linear", "steady"]'
    require((src/compiler).read_text(encoding="utf-8")==(
            parent/compiler).read_text(encoding="utf-8").replace(rule,rule[:-1]+', "p610"]')
            and digest(HERE/"codec.wgsl")==files[shader],"codec shader registration or source changed")
    spv = (src/shader).with_suffix(".spv")
    require(digest(spv)==manifest["p610"],"codec shader binary differs")
    return dict(parent_sha256=manifest["parent"],p68=proof,trace_sha256=proof["trace_sha256"],
                codec_entries=codec_entries(spv.read_bytes()),codec_spv=manifest["p610"],
                codec_source=files[shader],bridge_sha256=files[bridge],opaque=proof["opaque"])


def settings(plan,report):
    opts = p68.settings(plan,report)
    flag = opts["compress"]
    require(type(flag) is bool and plan["env"]["SB4_P610"]==str(int(flag))
            and report["compress"] is flag,"compression launch/report mismatch")
    if flag:
        match(opts,direct=True,early=True,transfer="both",rate=1)
    hybrid_mode(opts,plan["env"],report)
    return opts


def hybrid_mode(opts,env,report):
    if "hybrid" not in opts:
        require("SB4_P610_HYBRID" not in env and "hybrid" not in report,"missing hybrid request")
        return False
    active=opts["hybrid"]
    require(type(active) is bool and (not active or opts["compress"] is True)
            and env.get("SB4_P610_HYBRID")==str(int(active)) and report.get("hybrid") is active,
            "hybrid launch/report mismatch")
    return active


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    plan,report = [read(folder/path) for path in ("plan.json","report.json")]
    opts = settings(plan,report)
    hybrid = opts.get("hybrid",False)
    sources = source_evidence(plan["build"])
    # Only the private P6.8 verifier instance gets a new source proof and
    # executable path. The image, P3/P41 DMA, schedule and soak checks run
    # on the actual unmodified P6.10 logs and files.
    def verified(m):
        require(m==plan["build"],"run changed during source validation")
        return sources
    old = p68.source_evidence,p67.build,p64.build
    try:
        p68.source_evidence,p67.build,p64.build = verified,build,build
        result = p68.evaluate(name)
    finally:
        p68.source_evidence,p67.build,p64.build = old
    selected = {s["meta"]["trace_frame"]:s for s in result.get("samples",[]) if opts["direct"]}
    checked = []
    def capture(b,parts):
        if opts["compress"] and b["trace_frame"] in selected:
            checked.append(audit_packet_counts(folder,selected.pop(b["trace_frame"]),b,parts,hybrid))
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as log:
        wire = verify_wire(log,opts["compress"],samples=capture,with_direct=opts["direct"],hybrid=hybrid)
    require((not opts["compress"] or not selected) and wire["traces"]==result["lighting"]["traces"],
            "incomplete packet or sample coverage")
    if opts["direct"]:
        require(wire["raw_bytes"]==result["lighting"]["secondary"]["bytes"] and
                wire["packets"]==result["lighting"]["secondary"]["dma_segments"],
                "wire scope differs from logical transfer evidence")
    wire["samples"] = checked
    wire["bandwidth"] = bandwidth(folder,wire,opts["early"])
    if opts["soak"]:
        hashes = result["sha256"]
    else:
        hashes = {k:result[v+"_sha256"] for k,v in
                  (("game.log","log"),("plan.json","plan"),("report.json","report"))}
    for f in ("game.log","plan.json","report.json"):
        require(digest(folder/f)==hashes[f],f"{f} changed during wire verification")
    if "hybrid" in opts:
        result["hybrid"]=hybrid
    return dict(result,schema=result["schema"].replace("faceship.p68.","faceship.p610."),
                compress=opts["compress"],wire=wire)


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--check",action="store_true",help="verify without writing")
    parser.add_argument("--diagnostic",action="store_true",help="read-only incomplete soak inspection")
    args = parser.parse_args(argv)
    passed = True
    for name in args.ids:
        result = evaluate(name)
        passed &= result["passed"]
        wire = result["wire"]
        print(name,"diagnostic" if args.diagnostic else "PASS" if result["passed"] else "FAIL",
              "traces",wire["traces"],"logical bytes",wire["raw_bytes"],"sent bytes",wire["wire_bytes"],
              "sent/logical",round(wire["ratio"],6),"sample recounts",len(wire["samples"]),
              "primary copy GB/s",round(wire["bandwidth"]["primary_copy_GB_s"],3))
        if "image_check" in result:
            print("  pairs",result["image_check"]["pairs"],"seam",result["image_check"]["seam"])
        if result.get("reasons"):
            print(result["reasons"])
        out = ROOT/"runs"/name/("stability.json" if "statistics" in result else "p610-check.json")
        if not args.diagnostic:
            if out.exists():
                require(read(out)==json.loads(json.dumps(result,allow_nan=False)),"saved result differs")
            elif not args.check and result["passed"]:
                p68.stability.save(out,result)
    return 0 if passed or args.diagnostic else 1


if __name__=="__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
