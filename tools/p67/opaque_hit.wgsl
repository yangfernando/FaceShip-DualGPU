// The TLAS references triangle geometry only. With CullNoOpaque the traversal
// drops non-opaque candidates, so there is no candidate list or alpha test.
// Keep the exact RayDesc including nearest/first-hit and back-face flags.
fn p67_opaque_hit(origin: vec3<f32>, dir: vec3<f32>, t_min: f32, t_max: f32, flags: u32, mask: u32) -> Hit {
    var q: ray_query;
    rayQueryInitialize(&q, scene, RayDesc(flags, mask, t_min, t_max, origin, dir));
    rayQueryProceed(&q);
    let c = rayQueryGetCommittedIntersection(&q);
    if (c.kind == RAY_QUERY_INTERSECTION_NONE) {
        var miss: Hit;
        miss.found = false;
        return miss;
    }
    return Hit(true, c.t, c.instance_custom_data + c.geometry_index, c.primitive_index, c.barycentrics, c.front_face);
}

