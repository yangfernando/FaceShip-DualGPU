"""Inject P2 bounce dispatches in a disposable copy of the locked FaceShip v1.1.4 source."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Expected a single P2 split anchor: {old!r}")
    return source.replace(old, new)


def splice(source, first, after, replacement):
    if source.count(first) != 1 or source.count(after) != 1:
        raise ValueError(f"P2 emitter section changed: {first!r}")
    return source[:source.index(first)] + replacement + source[source.index(after):]


BOUNCE = """fn cs_bounce(@builtin(global_invocation_id) p2_local: vec3<u32>) {
    // The scene dispatch's corner-count word is rebound during cs_bounce.
    // All reads, phase selection, sample pairs, stores and padding clears below
    // use exactly the same global output coordinates as the unpartitioned pass.
    let id = vec3<u32>(p2_local.x, p2_local.y + (trace.corners & 65535u), p2_local.z);
    if (trace.corners != 0u && id.y >= (trace.corners >> 16u)) {
        return;
    }"""


def stable_materials(source):
    """Audit variant: preserve the 64 local samples, fix floating-point and list order."""
    source = splice(source, "// Adds `v` to the float",
                    "// The colour draw", "")
    source = once(source, """@compute @workgroup_size(64)
fn cs_material(@builtin(workgroup_id) group: vec3<u32>, @builtin(local_invocation_index) i: u32) {""",
                  """var<workgroup> p2_shown: array<vec4<f32>, 64>;
var<workgroup> p2_own: array<vec3<f32>, 64>;

fn p2_material_sample(group: vec3<u32>, i: u32) {""")
    return splice(source, "    let at = r * 8u;\n    gather_in(at, area * shown.r);",
                  "    if (r >= trace.records) {\n        return;\n    }\n    if ((records[r].flags & 1024u) == 0u)",
                  """    p2_shown[i] = vec4<f32>(area * shown, area);
    p2_own[i] = area * own;
}

@compute @workgroup_size(64)
fn cs_material(@builtin(workgroup_id) group: vec3<u32>, @builtin(local_invocation_index) i: u32) {
    // Early returns in the sample routine still reach this uniform barrier.
    p2_shown[i] = vec4<f32>(0.0);
    p2_own[i] = vec3<f32>(0.0);
    p2_material_sample(group, i);
    workgroupBarrier();
    if (i == 0u && group.x < trace.records) {
        var sums = vec4<f32>(0.0);
        var base = vec3<f32>(0.0);
        for (var k = 0u; k < MATERIAL_TRIES; k++) {
            sums += p2_shown[k];
            base += p2_own[k];
        }
        let at = group.x * 8u;
        for (var j = 0u; j < 3u; j++) {
            atomicStore(&gathered[at + j], bitcast<u32>(sums[j]));
            atomicStore(&gathered[at + j + 3u], bitcast<u32>(base[j]));
        }
        atomicStore(&gathered[at + 6u], bitcast<u32>(sums.w));
    }
}

@compute @workgroup_size(1)
fn cs_material_end() {
    // Audit only. A single lane builds the compact list in record order.
    for (var r = 0u; r < trace.records; r++) {
        p2_material_end_record(r);
    }
}

fn p2_material_end_record(r: u32) {
""")


def patch(tree: Path, *, stable_emitters=False):
    render = tree / "crates/render"
    trace = render / "src/trace.rs"
    shader = render / "shaders/pathtrace.wgsl"
    rust, wgsl = (path.read_text(encoding="utf-8") for path in (trace, shader))
    # This project intentionally never writes either tracked checkout.
    if any((tree.resolve() == HERE.parents[1] / name) for name in ("upstream", "stock")):
        raise ValueError("P2 requires an isolated source tree")
    if wgsl.count("trace.corners") != 1 or "corner >= trace.corners" not in wgsl:
        raise ValueError("The corner-count push word is no longer exclusive to cs_scene")
    wgsl = once(wgsl, "fn cs_bounce(@builtin(global_invocation_id) id: vec3<u32>) {", BOUNCE)
    if stable_emitters:
        wgsl = stable_materials(wgsl)
        rust = once(rust, "d.cmd_dispatch(cmd, (scene.records.len() as u32).div_ceil(64), 1, 1);",
                    "d.cmd_dispatch(cmd, 1, 1, 1); // P2 deterministic emitter compaction")
    rust = once(rust, "    timer: Option<Timer>,", """    timer: Option<Timer>,
    p2_split_timer: Option<P2SplitTimer>,""")
    rust = once(rust, "            timer: Timer::new(gpu),", """            timer: Timer::new(gpu),
            p2_split_timer: None,""")
    row_source = "        let rows = self.targets.as_ref().map_or(extent.height, |t| t.rows);"
    rust = once(rust, row_source, row_source + """
        let p2_percent = p2_percentage()?;
        if p2_percent > 0 {
            if !matches!(options.rate, 1 | 2) || rows == 0 || rows.div_ceil(options.rate) > u16::MAX as u32 {
                return Err("unsupported P2 trace extent or rate".into());
            }
            if self.p2_split_timer.is_none() {
                self.p2_split_timer = Some(P2SplitTimer::new(gpu)?);
            }
            if let Some(t) = self.p2_split_timer.as_mut() {
                t.read_completed(gpu, f);
            }
        }""")
    rust = once(rust, """                    d.cmd_dispatch(cmd, extent.width.div_ceil(8 * rate), rows.div_ceil(8 * rate), 1);
                    if n == 1 {""", (HERE / "split_dispatch.rs").read_text(encoding="utf-8").rstrip()
                + "\n                    if n == 1 {")
    rust = once(rust, "            if let Some(t) = self.timer.take() {", """            if let Some(mut t) = self.p2_split_timer.take() {
                for slot in 0..FRAMES_IN_FLIGHT { t.read_completed(gpu, slot); }
                d.destroy_query_pool(t.pool, None);
            }
            if let Some(t) = self.timer.take() {""")
    rust += '\ninclude!("p2_split_timer.rs");\n'
    (render / "src/p2_split_timer.rs").write_bytes((HERE / "split_timer.rs").read_bytes())
    shader.write_text(wgsl, encoding="utf-8", newline="\n")
    trace.write_text(rust, encoding="utf-8", newline="\n")
