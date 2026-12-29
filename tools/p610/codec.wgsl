// All offsets below index 8-byte pairs of raw words. Pair 0 belongs to
// the transport. Each fixed record is [base, around mask, spec mask, 0].
// The base counts pairs from the first payload byte, not from pair 0.
struct P610Params {
    pixels: u32,
    // High bit selects the DMA-copied around plane. Never written to wire.
    capacity: u32,
}
var<immediate> params: P610Params;
@group(0) @binding(0) var<storage, read_write> planes: array<vec2<u32>>;
@group(0) @binding(1) var<storage, read_write> stream: array<vec2<u32>>;
@group(0) @binding(2) var<storage, read_write> counter: array<atomic<u32>>;

// Four 32-pixel records per workgroup, independent of hardware subgroup size.
var<workgroup> masks: array<atomic<u32>,8>;
var<workgroup> records: array<vec4<u32>,4>;

fn payload_start() -> u32 {
    return 1u + 2u * ((params.pixels + 31u) / 32u);
}

@compute @workgroup_size(128)
fn p610_encode(@builtin(workgroup_id) group: vec3<u32>,
               @builtin(num_workgroups) groups: vec3<u32>,
               @builtin(local_invocation_index) local: u32) {
    let pixel = (group.x + group.y * groups.x) * 128u + local;
    let chunk = pixel / 32u;
    let region = local / 32u;
    let lane = local % 32u;
    let bit = 1u << lane;
    let valid = pixel < params.pixels;
    let hybrid = (params.capacity & 0x80000000u) != 0u;
    let capacity = params.capacity & 0x7fffffffu;
    var a = vec2<u32>(0u);
    var s = vec2<u32>(0u);
    if (valid) {
        a = planes[pixel];
        s = planes[params.pixels + pixel];
    }
    if (local < 4u) {
        if (!hybrid) { atomicStore(&masks[2u*local], 0u); }
        atomicStore(&masks[2u*local+1u], 0u);
    }
    workgroupBarrier();
    // Keep every nonzero bit, including negative zero and NaN payloads.
    let keep_a = !hybrid && (a.x | a.y) != 0u;
    let keep_s = (s.x | (s.y & 0xffffu) | ((a.y ^ s.y) & 0xffff0000u)) != 0u;
    if (keep_a) { atomicOr(&masks[2u*region], bit); }
    if (keep_s) { atomicOr(&masks[2u*region+1u], bit); }
    workgroupBarrier();
    if (valid && lane == 0u) {
        var ma = 0u;
        if (!hybrid) { ma = atomicLoad(&masks[2u*region]); }
        let ms = atomicLoad(&masks[2u*region+1u]);
        let amount = countOneBits(ma) + countOneBits(ms);
        let base = atomicAdd(&counter[0], amount);
        records[region] = vec4<u32>(base, ma, ms, amount);
        stream[1u+2u*chunk] = vec2<u32>(base, ma);
        stream[2u+2u*chunk] = vec2<u32>(ms, 0u);
    }
    // Tail lanes participate in every barrier, then leave before indexing.
    workgroupBarrier();
    if (!valid) { return; }
    let r = records[region];
    if (r.x > capacity || r.w > capacity-r.x || (hybrid && r.x < params.pixels)) { return; }
    let first = payload_start() + r.x;
    let lower = bit - 1u;
    if (keep_a) {
        stream[first + countOneBits(r.y & lower)] = a;
    }
    if (keep_s) {
        stream[first + countOneBits(r.y) + countOneBits(r.z & lower)] = s;
    }
}

@compute @workgroup_size(128)
fn p610_decode(@builtin(workgroup_id) group: vec3<u32>,
               @builtin(num_workgroups) groups: vec3<u32>,
               @builtin(local_invocation_index) local: u32) {
    let pixel = (group.x + group.y * groups.x) * 128u + local;
    if (pixel >= params.pixels) { return; }
    let hybrid = (params.capacity & 0x80000000u) != 0u;
    let capacity = params.capacity & 0x7fffffffu;
    let chunk = pixel / 32u;
    let bit = 1u << (pixel % 32u);
    let lower = bit - 1u;
    let header = stream[1u+2u*chunk];
    let base = header.x;
    let ma = header.y;
    let ms = stream[2u+2u*chunk].x;
    let amount = countOneBits(ma) + countOneBits(ms);
    if (base > capacity || amount > capacity-base) { return; }
    let first = payload_start() + base;
    var a = vec2<u32>(0u);
    if (hybrid) {
        if (ma != 0u || base < params.pixels) { return; }
        a = stream[payload_start() + pixel];
    } else if ((ma & bit) != 0u) {
        a = stream[first + countOneBits(ma & lower)];
    }
    var s = vec2<u32>(0u, a.y & 0xffff0000u);
    if ((ms & bit) != 0u) {
        s = stream[first + countOneBits(ma) + countOneBits(ms & lower)];
    }
    planes[pixel] = a;
    planes[params.pixels + pixel] = s;
}
