    // This is reached only during the diffuse path's shadow queries. The
    // first surface's glow/giver rays and later reflections retain gather.
    if ((shadow_flags & RAY_FLAG_CULL_NO_OPAQUE) != 0u && (mask & MASK_SEE_THROUGH) == 0u) {
        var start = t_min;
        for (var n = 0u; n < GATHERS; n++) {
            let solid = p67_opaque_hit(origin, dir, start, t_max, select(RAY_FLAG_TERMINATE_ON_FIRST_HIT, RAY_FLAG_NONE, nearest) | flags | shadow_flags, mask);
            if (solid.found && is_lid(solid)) {
                start = solid.t + 0.02;
                continue;
            }
            if (solid.found) {
                blocked = true;
                blocked_front = solid.front;
                blocked_t = solid.t;
                blocked_by_player = (records[solid.record].flags & PLAYER) != 0u;
                return vec3<f32>(0.0);
            }
            break;
        }
        return through;
    }
