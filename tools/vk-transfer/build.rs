use naga::{back::spv, front::wgsl, valid::*};

fn main() {
    compile("pattern", include_str!("src/pattern.wgsl"));
    compile("load", include_str!("src/load.wgsl"));
}

fn compile(name: &str, source: &str) {
    println!("cargo:rerun-if-changed=src/{name}.wgsl");
    let module = wgsl::parse_str(source).unwrap_or_else(|e| panic!("{}", e.emit_to_string(source)));
    let info = Validator::new(ValidationFlags::all(), Capabilities::all())
        .validate(&module)
        .unwrap();
    let options = spv::Options {
        lang_version: (1, 3),
        ..Default::default()
    };
    let code = spv::write_vec(&module, &info, &options, None).unwrap();
    let bytes: Vec<u8> = code.into_iter().flat_map(u32::to_le_bytes).collect();
    std::fs::write(
        std::path::Path::new(&std::env::var("OUT_DIR").unwrap()).join(format!("{name}.spv")),
        bytes,
    )
    .unwrap();
}
