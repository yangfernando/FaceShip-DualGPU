// Standalone arithmetic workload, no access to the transferred textures or staging buffers.
struct Constants { serial: u32, rounds: u32, unused: u32, }
var<immediate> params: Constants;
@group(0) @binding(2) var<storage, read_write> sums: array<u32>;
var<workgroup> subtotal: atomic<u32>;

@compute @workgroup_size(64)
fn load_work(@builtin(global_invocation_id) id: vec3<u32>,
             @builtin(local_invocation_index) local: u32,
             @builtin(workgroup_id) group: vec3<u32>) {
    if local == 0u { atomicStore(&subtotal, 0u); }
    workgroupBarrier();
    var x = id.x * 0x9e3779b9u + params.serial;
    for (var i = 0u; i < params.rounds; i++) {
        x = (x ^ (x >> 13u)) * 0x85ebca6bu;
        x = (x ^ (x >> 16u)) * 1664525u + i;
    }
    atomicAdd(&subtotal, x);
    workgroupBarrier();
    if local == 0u { sums[group.x] = atomicLoad(&subtotal); }
}
