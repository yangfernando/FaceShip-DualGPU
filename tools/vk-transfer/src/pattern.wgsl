// Use only positive, finite, exactly representable f16 values for transferred pixels.
// Each of the four words encodes 13 bits. Full tag: X, Y, serial number, plane.
struct Constants { serial: u32, split: u32, clear: u32, }
var<immediate> params: Constants;
@group(0) @binding(0) var around: texture_storage_2d<rgba16float, read_write>;
@group(0) @binding(1) var specular: texture_storage_2d<rgba16float, read_write>;
struct Status { errors: atomic<u32>, groups: atomic<u32>, first: atomic<u32>, }
@group(0) @binding(2) var<storage, read_write> status: Status;

fn tag(p: vec2<u32>, plane: u32) -> vec4<f32> {
    let n = params.serial;
    let a = (p.x ^ (n & 8191u)) | ((p.y ^ ((n * 67u) & 8191u)) << 16u);
    let b = (n & 8191u) | (((n >> 13u) | (plane << 12u)) << 16u);
    return vec4<f32>(unpack2x16float(a | 0x20002000u), unpack2x16float(b | 0x20002000u));
}

@compute @workgroup_size(8, 8)
fn paint(@builtin(global_invocation_id) id: vec3<u32>) {
    if any(id.xy >= textureDimensions(around)) { return; }
    textureStore(around, id.xy, select(tag(id.xy, 0u), vec4<f32>(-1.0), params.clear != 0u));
    textureStore(specular, id.xy, select(tag(id.xy, 1u), vec4<f32>(-1.0), params.clear != 0u));
}

@compute @workgroup_size(8, 8)
fn check(@builtin(global_invocation_id) id: vec3<u32>, @builtin(local_invocation_index) local: u32) {
    if local == 0u { atomicAdd(&status.groups, 1u); }
    let size = textureDimensions(around);
    if any(id.xy >= size) { return; }
    let a = select(tag(id.xy, 0u), vec4<f32>(-1.0), id.y < params.split);
    let b = select(tag(id.xy, 1u), vec4<f32>(-1.0), id.y < params.split);
    if any(textureLoad(around, id.xy) != a) || any(textureLoad(specular, id.xy) != b) {
        atomicAdd(&status.errors, 1u);
        atomicMin(&status.first, id.y * size.x + id.x);
    }
}
