"""Separate primary remote 8x8 probe lanes without changing the audit SPV."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"unknown P6.7 compact anchor {key[:100]!r}")
    return text.replace(key,value)


def shader(text):
    # Generate a separate shader module so both control and audit dispatches
    # retain the exact original pathtrace.spv, including the specialization.
    # The body starting at p62_count is shared verbatim by both modules.
    text = once(text, "fn cs_direct(@builtin(global_invocation_id) id: vec3<u32>) {", """
fn cs_direct(@builtin(global_invocation_id) p67_lane: vec3<u32>) {
    let p67_sparse = (trace.paths & 1024u) != 0u;
    let p67_first = ((trace.corners & 65535u) + 4u) / 8u;
    let p67_sample = (p67_lane.xy + vec2<u32>(0u, p67_first)) * 8u + vec2<u32>(3u);
    let id = select(p67_lane, vec3<u32>(p67_sample,0u), p67_sparse);""")
    key = """    let p62_remote = (trace.paths & 256u) != 0u &&
        id.y >= (trace.corners & 65535u) && id.y < (trace.corners >> 16u);"""
    return once(text,key,key+"""
    // Exactly one invocation sees each pixel. This includes every first hit,
    // miss, material, guide and the original per-64 lighting statistics.
    let p67_sampled = p62_remote && (id.x & 7u) == 3u && (id.y & 7u) == 3u;
    if (p67_sparse != p67_sampled) { return; }""")


def instrument(text):
    key = 'static SHADER: &[u8] = include_bytes!("../shaders/pathtrace.spv");'
    text = once(text,key,key+'\nstatic P67_SHADER: &[u8] = include_bytes!("../shaders/direct_compact.spv");')
    text = once(text,"[&'static [u8]; 2] {\n    [SHADER, DENOISE]",
                "[&'static [u8]; 3] {\n    [SHADER, DENOISE, P67_SHADER]")
    key = "    // Each pipeline is made in a thread of its own: the driver compiles those of one call one"
    text = once(text,key,"""    // Append after the optional alternate shaders. This preserves all P6.4
    // pipeline indices. The reference and primary controls still use entry 2.
    let p67_extra = if !local && crate::renderer::p67_requested() {
        let variant = match module(P67_SHADER) {
            Ok(m) => m,
            Err(e) => {
                for m in modules.into_iter().chain(shader_b) {
                    unsafe { d.destroy_shader_module(m, None) };
                }
                return Err(e);
            }
        };
        entries.push((variant,c"cs_direct",layout,true));
        Some(variant)
    } else { None };
"""+key)
    key = "        d.destroy_shader_module(shader, None);"
    text = once(text,key,key+"""
        if let Some(extra) = p67_extra { d.destroy_shader_module(extra,None); }""")
    key = "    guides_pipeline: vk::Pipeline,"
    text = once(text,key,key+"\n    p67_compact_pipeline: Option<vk::Pipeline>,")
    key = "            guides_pipeline: vk::Pipeline::null(),"
    text = once(text,key,key+"""
            p67_compact_pipeline: (!local && crate::renderer::p67_requested()).then(vk::Pipeline::null),""")
    key = '        let made = compiling.join().map_err(|_| "path tracing: compiling stopped".to_string())??;'
    text = once(text,key,key.replace("let made","let mut made")+"""
        if self.p67_compact_pipeline.is_some() {
            self.p67_compact_pipeline = Some(made.pop().ok_or("missing P6.7 compact pipeline")?);
        }""")
    key = ".chain([self.guides_pipeline]) {"
    text = once(text,key,".chain([self.guides_pipeline]).chain(self.p67_compact_pipeline) {")
    text = once(text,'                if compact { return Err("P6.7 compact shader not installed".into()); }\n',"")
    # Run after the original audit and diagnostic direct calls. Both compact
    # dispatches still see the unmodified remote row bounds and all audit flags.
    key = """                        if let Some(job) = p67.as_mut() {
                            job.dense(d,cmd);
                        } else {"""
    text = once(text,key,"""                        if let Some(job) = p67.as_mut() {
                            if job.compact {
                                let variant = self.p67_compact_pipeline.ok_or("P6.7 missing direct variant")?;
                                d.cmd_bind_pipeline(cmd,vk::PipelineBindPoint::COMPUTE,variant);
                            }
                            job.dense(d,cmd);
                            if job.compact && job.sparse != 0 {
                                let cols = (job.width+4)/8;
                                let lines = (job.hi+4)/8-(job.lo+4)/8;
                                d.cmd_push_constants(cmd,self.layout,vk::ShaderStageFlags::COMPUTE,
                                    std::mem::offset_of!(Constants,paths) as u32,
                                    &(p62_flags | 1024u32).to_ne_bytes());
                                d.cmd_dispatch(cmd,cols.div_ceil(8),lines.div_ceil(8),1);
                                job.extra += 1;
                            }
                        } else {""")
    return text


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree/".git").exists() or any(tree.is_relative_to(root/p) for p in ("upstream","stock")) or (
            tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p67")):
        raise ValueError("use a private P6.7 source archive")
    render = tree/"crates/render"
    original = render/"shaders/pathtrace.wgsl"
    variant = render/"shaders/direct_compact.wgsl"
    compiler = tree/"tools/shaders/src/main.rs"
    trace = render/"src/trace.rs"
    renderer = render/"src/renderer.rs"
    if variant.exists() or any(not p.resolve().is_relative_to(tree) for p in
                              (original,variant,compiler,trace,renderer)):
        raise ValueError("P6.7 compact paths outside archive or target already present")
    build = compiler.read_text(encoding="utf-8")
    key = '    list.push(Shader { sources: vec![dir.join("uber.wgsl"), dir.join("pathtrace.wgsl")], defines: &["PATHTRACE", "LOOPS"], spv: dir.join("pathtrace.spv") });'
    build = once(build,key,key+"\n"+key.replace("pathtrace.","direct_compact."))
    cache = renderer.read_text(encoding="utf-8")
    cache = once(cache, "trace::shaders()[1]].concat()", "trace::shaders()[1], trace::shaders()[2]].concat()")
    outputs = {variant:shader(original.read_text(encoding="utf-8")),compiler:build,
               trace:instrument(trace.read_text(encoding="utf-8")),renderer:cache}
    for path, data in outputs.items():
        path.write_text(data,encoding="utf-8",newline="\n")
