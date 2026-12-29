"""Verify P6.7 bounce variant provenance, selection and packet layout offline.

python -B tools/p67/opaque_check.py RUN_ID [RUN_ID ...]

This checks identity and routing. Exact same-draw numerical equivalence
is established separately by check.py on the sampled seven image pairs.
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
ROOT = HERE.parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location("_p67_variant_"+name,HERE/(name+".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sub = load("subcheck")
require, match = sub.require, sub.match
# P6.7 secondary build (pre-variant) used by p67-cove-fixed-02. Keep the
# transport implementation pinned independently of the new build manifest.
BRIDGE = "03d5e55468d9afcec72617df7a5cfa1968c569dab9b59afd3bb1126b453e54f0"


def read(file):
    return json.loads(file.read_text(encoding="utf-8-sig"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def expected(active, worker, audit):
    require(worker in (0,1) and active in (0,1) and audit in (0,1),"invalid variant or role")
    return dict(worker=int(worker),enabled=int(active),audit=int(audit),
                reference=int(audit and not worker))


def compute_entries(binary):
    """Read the actual SPIR-V OpEntryPoint names, rejecting malformed instruction sizes."""
    require(len(binary)>=20 and len(binary)%4==0 and binary[:4]==b"\x03\x02\x23\x07",
            "invalid SPIR-V header")
    offset, entries = 20, []
    while offset<len(binary):
        opcode,size = struct.unpack_from("<HH",binary,offset)
        end = offset+size*4
        require(size and end<=len(binary),"truncated SPIR-V instruction")
        if opcode==15:
            require(size>=4,"malformed OpEntryPoint")
            model = struct.unpack_from("<I",binary,offset+4)[0]
            name,zero,_ = binary[offset+12:end].partition(b"\0")
            require(name and zero,"unterminated SPIR-V entry")
            if model==5:
                entries.append(name.decode("utf-8"))
        offset=end
    require(entries.count("cs_bounce")==1,"missing or duplicate compute cs_bounce")
    return sorted(entries)


def check_source(original, candidate):
    """Recreate from the frozen source, and retain the original bounce entry."""
    variant = load("opaque")
    require(candidate==variant.shader(original), "unexpected auxiliary WGSL source")
    entry = "fn cs_bounce("
    require(original.count(entry)==candidate.count(entry)==1 and
            candidate.split(entry)[1]==original.split(entry)[1], "the bounce entry changed")
    require("if ((flags & RAY_FLAG_CULL_NO_OPAQUE) != 0u)" in candidate and
            "if ((shadow_flags & RAY_FLAG_CULL_NO_OPAQUE) != 0u && (mask & MASK_SEE_THROUGH) == 0u)" in candidate
            and candidate.count("RAY_FLAG_FORCE_OPAQUE")==original.count("RAY_FLAG_FORCE_OPAQUE"),
            "opaque shortcut changes which rays are considered")


def routing(base, src):
    # Compare the entire original pre-split reference, including its initial
    # bindings, full direct and bounce grids, captures and sentinel clears.
    begin = "if n == 0 && p62_active {"
    end = "                        memory_barrier(everything);\n                    }\n                    if !p3_worker {"
    require(base.count(begin)==src.count(begin)==1,"missing original lighting reference")
    ref = base[base.index(begin):base.index(end,base.index(begin))+len(end)]
    require(src.count(ref)==1 and ref.count("d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);")==2
            and "COMPUTE,bounce);" in ref and "rb.copy(d,cmd,targets" in ref, "reference is no longer full-grid")
    anchors = ('static SHADER: &[u8] = include_bytes!("../shaders/pathtrace.spv");',
               'include_bytes!("../shaders/opaque_bounce.spv")',
               'let shader = module(other.as_deref().unwrap_or(SHADER))?;',
               '(shader, c"cs_bounce", layout, false)', 'module(P67_OPAQUE)',
               'entries.push((variant,c"cs_bounce",layout,false))',
               'self.p67_opaque_pipeline = Some(made.pop()',
               'self.trace_pipelines = [made[2], made[3], made[7], made[10], made[11]];',
               'let mut pipelines = self.trace_pipelines;',
               'let [mut direct, bounce, layer, pick, fix] = pipelines;',
               ref,
               'let p67_opaque = p67.is_some() && crate::renderer::p67_opaque();',
               'let physical_pipeline = if p67_opaque {',
               'self.p67_opaque_pipeline.ok_or(', '} else { pipeline };',
               'let mut dispatch_band = |cb:',
               'd.cmd_bind_pipeline(cb, vk::PipelineBindPoint::COMPUTE, physical_pipeline);',
               'job.dispatch(lo,hi,launch);',
               'job.finish(key.trace,key.game,p3_worker,f)?;', '"[p67-opaque] trace_frame=')
    pos = 0
    for key in anchors:
        pos = src.index(key,pos)+len(key)
    require(src.count("physical_pipeline")==2 and src.count("module(P67_OPAQUE)")==1 and
            "vk::GeometryTypeKHR::AABBS" not in src and ".geometry_type(vk::GeometryTypeKHR::TRIANGLES)" in src,
            "unexpected auxiliary binding or geometry")
    return hashlib.sha256(ref.encode()).hexdigest()


def source_evidence(manifest, tree=None):
    tree = Path(tree) if tree is not None else ROOT/"build/p67/src"
    baseline = ROOT/"build/p64"
    prior = read(baseline/"manifest.json")
    native = "crates/render/shaders/pathtrace.wgsl"
    auxiliary = "crates/render/shaders/opaque_bounce.wgsl"
    trace = "crates/render/src/trace.rs"
    bridge = "crates/render/src/p3_bridge.rs"
    compiler = "tools/shaders/src/main.rs"
    require(manifest["commit"]==prior["commit"] and manifest["stable_emitters"] is True,
            "different upstream source or emitter mode")
    for key in (native,auxiliary,trace,bridge,compiler,"crates/render/src/renderer.rs"):
        require(digest(tree/key)==manifest["sources"][key],f"changed source: {key}")
    for name in ("opaque.py","opaque_hit.wgsl","opaque_shadow.wgsl"):
        require(digest(HERE/name)==manifest["tools"]["tools/p67/"+name],f"changed generator: {name}")
    require(manifest["sources"][bridge]==BRIDGE, "changed bridge implementation")
    require(manifest["sources"][native]==prior["sources"][native] and
            digest(baseline/"src"/trace)==prior["sources"][trace],"changed baseline shader or reference")
    check_source((tree/native).read_text(encoding="utf-8"),(tree/auxiliary).read_text(encoding="utf-8"))
    ref = routing((baseline/"src"/trace).read_text(encoding="utf-8"),(tree/trace).read_text(encoding="utf-8"))
    rule = 'list.push(Shader { sources: vec![dir.join("uber.wgsl"), dir.join("pathtrace.wgsl")], defines: &["PATHTRACE", "LOOPS"], spv: dir.join("pathtrace.spv") });'
    script = (tree/compiler).read_text(encoding="utf-8")
    require(script.count(rule)==script.count(rule.replace("pathtrace.","opaque_bounce."))==1,
            "variant must be compiled with the same defines")
    a,b = [(tree/f).with_suffix(".spv") for f in (native,auxiliary)]
    require(prior["pathtrace"]==manifest["p64_pathtrace"]==manifest["pathtrace"]==digest(a) and
            manifest["opaque_bounce"]==digest(b)!=manifest["pathtrace"],"shader binary changed or aliased")
    entries = compute_entries(b.read_bytes())
    require(entries==compute_entries(a.read_bytes()),"unmatched compute entry points")
    return dict(reference_block_sha256=ref,original_spv=manifest["pathtrace"],
                opaque_spv=manifest["opaque_bounce"],opaque_source=manifest["sources"][auxiliary],
                bridge_sha256=BRIDGE,entry="cs_bounce")


def verify(lines, opts):
    """Verify all live draws in one pass, pairing even late DMA retirements."""
    if not isinstance(opts,dict):
        opts = vars(opts)
    if isinstance(lines,str):
        lines = io.StringIO(lines)
    active = opts["opaque"]
    require(type(active) is bool,"opaque must be a boolean")
    enabled = opts.get("direct",True) and opts.get("dual",True)
    if not enabled:
        require(not active and not any(line.startswith("[p67-opaque]") for line in lines),
                "variant cannot run without two-card direct lighting")
        return dict(enabled=False,traces=0,bytes=0)
    frames = set(opts.get("frames") or ())
    counts = [0,0]
    reference = set()
    early = opts.get("early",True)
    packets = {}
    def checked():
        secondary = job = None
        for line in lines:
            if line.startswith(("[p67-error]", "[p66-error]", "[p3-error]", "[p66-probe]")):
                raise ValueError(f"failure or non-production probe: {line[:100]}")
            if line.startswith("[p67-secondary] "):
                require(secondary is None and job is None,"missing bounce variant or dispatch")
                secondary = sub.fields(line)
            elif line.startswith("[p67-opaque]"):
                require(secondary is not None and job is None,"unpaired or duplicate opaque selection")
                job = sub.fields(line)
                ident = {k:secondary[k] for k in ("trace_frame","game_frame","slot")}
                role = secondary["worker"]
                audit = int(ident["game_frame"] in frames)
                wanted = dict(**ident,**expected(active,role,audit))
                require(job==wanted, f"wrong variant or audit pipeline at {ident}")
            elif line.startswith("[p3-dispatch] "):
                d = sub.fields(line)
                require(job is not None, "missing opaque selection")
                match(d,**{k:job[k] for k in ("trace_frame","game_frame","worker","slot","audit")},
                      full=job["reference"])
                role = job["worker"]
                counts[role] += 1
                if job["reference"]:
                    reference.add((job["trace_frame"],job["game_frame"]))
                if early:
                    pixels = d["trace_width"]*(d["worker_hi"]-d["worker_lo"])
                    packets[job["trace_frame"],role] = dict(game_frame=job["game_frame"],slot=job["slot"],
                        pci=d["pci"],lo=d["worker_lo"],hi=d["worker_hi"],segments=min(4,d["worker_hi"]-d["worker_lo"]),
                        direct_bytes=pixels*8,bounce_bytes=pixels*16,bytes=pixels*24)
                    require(len(packets)<=32,"missing early transfer retirement")
                secondary = job = None
            elif line.startswith("[p63-early] "):
                row = sub.fields(line)
                key = row["trace_frame"],row["worker"]
                require(key in packets, f"unexpected early transfer {key}")
                match(row,**packets.pop(key))
            yield line
        require(secondary is None and job is None and not packets,"incomplete pipeline or early transfer evidence")

    # Validate renderer slots/PCI, row cuts, every physical and logical band,
    # 8+16 B per pixel, and both endpoints' original query-pair counts.
    physical = sub.verify(checked(),opts)
    n = physical["traces"]
    require(counts==[n,n] and {g for _,g in reference}==frames,"missing audited frame or device mode")
    return dict(enabled=active,traces=n,references=len(reference),bytes=physical["bytes"],
                dma_segments=physical["dma_segments"],early_packets=n if early else 0,
                primary=dict(selected=n if active else 0,original=n if not active else 0),
                worker=dict(selected=n if active else 0,original=n if not active else 0))


def evaluate(name):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name),"invalid run ID")
    folder = (ROOT/"runs"/name).resolve()
    require(folder.parent==(ROOT/"runs").resolve(),"outside runs")
    plan,report = [read(folder/file) for file in ("plan.json","report.json")]
    opts,env = plan["options"],plan["env"]
    require(opts["id"]==name and opts["route"]!="play" and report["requested"]==opts
            and report["passed"] is True and report["dual"] is True and not report["fallback"]
            and opts["dual"] is True and opts["direct"] is True and type(opts["opaque"]) is bool,
            "expected a scripted dual direct run")
    match(env,SB4_P67="1",SB4_P67_OPAQUE=str(int(opts["opaque"])),SB4_P67_SECONDARY=str(opts["secondary"]))
    match(report["lighting"],opaque=opts["opaque"],secondary=opts["secondary"])
    require(not {"SB4_PT_SHADER","SB4_PT_SHADER_B","SB4_PT_CYCLE","SB4_PT_DEBUG"}.intersection(env),
            "runtime shader override")
    build = ROOT/"build/p67"
    require(plan["build"]==read(build/"manifest.json") and plan["exe_sha256"]==
            plan["build"]["exe"]==digest(build/"target/release/sb4-game.exe"),"different build")
    sources = source_evidence(plan["build"])
    with (folder/"game.log").open(encoding="utf-8",errors="replace") as stream:
        result = verify(stream,opts)
    require(report["plans"]==(result["traces"] if opts["adaptive"] else 0)
            and report["early_samples"]==2*result["early_packets"], "wrong reported totals")
    return dict(result,source=sources)


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    try:
        for name in parser.parse_args().ids:
            print(name,json.dumps(evaluate(name),allow_nan=False))
    except (OSError,ValueError,TypeError,KeyError,IndexError,OverflowError) as error:
        sys.exit(f"FAIL: {error}")
