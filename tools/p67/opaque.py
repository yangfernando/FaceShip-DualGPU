"""Specialize the existing CullNoOpaque traversal on the P6.7 bounce path.

The original shader is still the only reference. The optional module changes
neither the input rays nor the flags used for filtering, nearest-hit queries,
two-sided surfaces, near-surface retries, player shadows or alpha tests.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"unknown P6.7 opaque anchor {key[:90]!r}")
    return text.replace(key,value)


def shader(text):
    # Never promote a ray to opaque. Optimize only queries which already
    # suppress all non-opaque candidates in the original shader.
    for key in ("shadow_flags = RAY_FLAG_CULL_NO_OPAQUE;",
                "select(RAY_FLAG_NONE, RAY_FLAG_CULL_NO_OPAQUE, bounce > 0u)",
                "shadow_flags = RAY_FLAG_NONE;",
                "let g = gather(origin, dir, start, to, select(RAY_FLAG_TERMINATE_ON_FIRST_HIT, RAY_FLAG_NONE, nearest) | flags | shadow_flags, m, since);"):
        if text.count(key) != 1:
            raise ValueError("unexpected bounce ray selection")
    key = "fn shoot_between(origin: vec3<f32>, dir: vec3<f32>, t_min: f32, t_max: f32, flags: u32, mask: u32, width: f32) -> Hit {"
    text = once(text,key,(HERE/"opaque_hit.wgsl").read_text(encoding="utf-8")+"\n"+key+"""
    if ((flags & RAY_FLAG_CULL_NO_OPAQUE) != 0u) {
        return p67_opaque_hit(origin, dir, t_min, t_max, flags, mask);
    }""")
    key = """fn light_between(origin: vec3<f32>, dir: vec3<f32>, t_min: f32, t_max: f32, mask: u32, flags: u32) -> vec3<f32> {
    var through = vec3<f32>(1.0);
    blocked = false;
    blocked_by_player = false;
"""
    return once(text,key,key+(HERE/"opaque_shadow.wgsl").read_text(encoding="utf-8")+"\n")


def instrument(text):
    if ("vk::GeometryTypeKHR::AABBS" in text or
        ".geometry_type(vk::GeometryTypeKHR::TRIANGLES)" not in text):
        raise ValueError("P6.7 expects triangle-only ray queries")
    key = 'static P67_SHADER: &[u8] = include_bytes!("../shaders/direct_compact.spv");'
    text = once(text,key,key+'\nstatic P67_OPAQUE: &[u8] = include_bytes!("../shaders/opaque_bounce.spv");')
    text = once(text,"[&'static [u8]; 3] {\n    [SHADER, DENOISE, P67_SHADER]",
                "[&'static [u8]; 4] {\n    [SHADER, DENOISE, P67_SHADER, P67_OPAQUE]")
    key = "    // Each pipeline is made in a thread of its own: the driver compiles those of one call one"
    text = once(text,key,"""    // Original cs_bounce stays at index 3. This extra pipeline has the
    // same entry point, specialization and pipeline creation flags.
    let p67_opaque_module = if crate::renderer::p67_requested() {
        let variant = match module(P67_OPAQUE) {
            Ok(m) => m,
            Err(e) => {
                for m in modules.into_iter().chain(shader_b).chain(p67_extra) {
                    unsafe { d.destroy_shader_module(m, None) };
                }
                return Err(e);
            }
        };
        entries.push((variant,c"cs_bounce",layout,false));
        Some(variant)
    } else { None };
"""+key)
    key = "        if let Some(extra) = p67_extra { d.destroy_shader_module(extra,None); }"
    text = once(text,key,key+"""
        if let Some(extra) = p67_opaque_module { d.destroy_shader_module(extra,None); }""")
    key = "    p67_compact_pipeline: Option<vk::Pipeline>,"
    text = once(text,key,key+"\n    p67_opaque_pipeline: Option<vk::Pipeline>,")
    key = "            p67_compact_pipeline: (!local && crate::renderer::p67_requested()).then(vk::Pipeline::null),"
    text = once(text,key,key+"""
            p67_opaque_pipeline: crate::renderer::p67_requested().then(vk::Pipeline::null),""")
    key = "        if self.p67_compact_pipeline.is_some() {"
    text = once(text,key,"""        if self.p67_opaque_pipeline.is_some() {
            self.p67_opaque_pipeline = Some(made.pop().ok_or("missing P6.7 opaque pipeline")?);
        }
"""+key)
    key = ".chain(self.p67_compact_pipeline) {"
    text = once(text,key,".chain(self.p67_compact_pipeline).chain(self.p67_opaque_pipeline) {")
    key = """                        let mut dispatch_band = |cb: vk::CommandBuffer, lo: u32, hi: u32| {
                            d.cmd_bind_pipeline(cb, vk::PipelineBindPoint::COMPUTE, pipeline);"""
    text = once(text,key,"""                        let p67_opaque = p67.is_some() && crate::renderer::p67_opaque();
                        let physical_pipeline = if p67_opaque {
                            self.p67_opaque_pipeline.ok_or("P6.7 opaque bounce unavailable")?
                        } else { pipeline };
                        let mut dispatch_band = |cb: vk::CommandBuffer, lo: u32, hi: u32| {
                            d.cmd_bind_pipeline(cb, vk::PipelineBindPoint::COMPUTE, physical_pipeline);""")
    key = "                            job.finish(key.trace,key.game,p3_worker,f)?;"
    text = once(text,key,key+"""
                            crate::p66_emit!("[p67-opaque] trace_frame={} game_frame={} worker={} slot={f} enabled={} audit={} reference={}",
                                key.trace,key.game,p3_worker as u8,p67_opaque as u8,audit as u8,full as u8);""")
    return text


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    if (tree/".git").exists() or any(tree.is_relative_to(root/p) for p in ("upstream","stock")) or (
            tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p67")):
        raise ValueError("use a private P6.7 source archive")
    render = tree/"crates/render"
    original = render/"shaders/pathtrace.wgsl"
    variant = render/"shaders/opaque_bounce.wgsl"
    compiler = tree/"tools/shaders/src/main.rs"
    trace = render/"src/trace.rs"
    renderer = render/"src/renderer.rs"
    if variant.exists() or any(not p.resolve().is_relative_to(tree) for p in
                              (original,variant,compiler,trace,renderer)):
        raise ValueError("P6.7 opaque paths outside archive or target already present")
    build = compiler.read_text(encoding="utf-8")
    key = '    list.push(Shader { sources: vec![dir.join("uber.wgsl"), dir.join("pathtrace.wgsl")], defines: &["PATHTRACE", "LOOPS"], spv: dir.join("pathtrace.spv") });'
    build = once(build,key,key+"\n"+key.replace("pathtrace.","opaque_bounce."))
    cache = renderer.read_text(encoding="utf-8")
    cache = once(cache, "trace::shaders()[2]].concat()", "trace::shaders()[2], trace::shaders()[3]].concat()")
    outputs = {variant:shader(original.read_text(encoding="utf-8")),compiler:build,
               trace:instrument(trace.read_text(encoding="utf-8")),renderer:cache}
    for path, data in outputs.items():
        path.write_text(data,encoding="utf-8",newline="\n")
