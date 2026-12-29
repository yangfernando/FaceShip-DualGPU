// Worker-only entry point. The upper/lower bounds are output rows. Reuse
// two push words only for this pipeline; cs_bounce receives the original budget.
@compute @workgroup_size(8, 8)
fn cs_worker_direct(@builtin(global_invocation_id) lane: vec3<u32>) {
    let first = trace.corners & 65535u;
    let end = trace.corners >> 16u;
    let sparse = (trace.paths & 1u) != 0u;
    let count = (trace.paths & 2u) != 0u;
    let shift = vec2<u32>(trace.phase % trace.rate, trace.phase / trace.rate);
    let q = lane.xy + vec2<u32>(0u, first);
    if (!sparse && q.y >= end) { return; }
    let pixel = select(q * trace.rate + shift, lane.xy * 8u + vec2<u32>(3u), sparse);
    if (pixel.x >= trace.width || pixel.y >= trace.height) { return; }
    if (sparse) {
        let row = pixel.y / trace.rate;
        // The dense pass already handled the statistics for these coordinates.
        if (row >= first && row < end && all(pixel % vec2<u32>(trace.rate) == shift)) {
            return;
        }
    }
    let id = vec3<u32>(pixel, 0u);
    let statistic = (id.x & 7u) == 3u && (id.y & 7u) == 3u;
    if (count) {
        atomicAdd(&layer_work[select(0u, 1u, sparse)], 1u);
        if (statistic) { atomicAdd(&layer_work[2], 1u); }
    }
    // LOCAL_SHOOT
    let at = id.y * trace.width + id.x;
    if (!hit.found) {
        if (!sparse) { met[at].record = NO_RECORD; }
        return;
    }
    if (count) { atomicAdd(&layer_work[3], 1u); }
    let s = surface(hit.record, hit.prim, hit.bary, dir, hit.t * trace.pixel_angle, false);
    let emit = emits[hit.record].whole.x;
    // shares.around needs the open, unoccluded light weights. Shadow queries
    // affect shares.direct only. The original 1/64 probes still need both.
    if (!statistic || (skip & 2048u) != 0u || emit >= 0.999) {
        shadow_reach = 0.0;
    }
    not_by = select(NO_RECORD, hit.record, (rec.flags & 128u) != 0u);
    leaving = s.face;
    main_light = vec3<f32>(0.0);
    relief.wanted = false;
    let here = shares(s, -dir, hit.record);
    leaving = vec3<f32>(0.0);
    if (!sparse) {
        // LOCAL_HIT
    }
    // LOCAL_STATISTICS
}
