"""Sparse P6.2 GPU reference and offline image comparison. No Vulkan imports."""
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PLANES = ("direct", "shade", "highlight", "guide", "motion", "around", "specular")


def once(source, key, value):
    if source.count(key) != 1:
        raise ValueError(f"P6.2 readback expected one {key!r} anchor")
    return source.replace(key, value)


def transformed(source):
    source = once(source, "struct P2Readback {", """struct P2Readback {
    p62_start: Option<u64>,
    p62_steps: u8,""")
    key = "        let host = gpu.create_host_buffer(offsets[8], vk::BufferUsageFlags::TRANSFER_DST)?;"
    source = once(source, key, """        // P2Readback is allocated only for explicitly selected game frames.
        // Keep the original P2 prefix and align the additional RGBA16F planes.
        let p62_start = if crate::renderer::p62_enabled() && !gpu.p2_worker && gpu.p3_bridge.is_some() {
            if c.rate != 1 { return Err("P6.2 direct readback needs full-density tracing".into()); }
            Some(offsets[8].next_multiple_of(256))
        } else { None };
        let capacity = p62_start.map_or(offsets[8], |start| start + 10 * plane);
        let host = gpu.create_host_buffer(capacity, vk::BufferUsageFlags::TRANSFER_DST)?;""")
    source = once(source, "            host, offsets, extent: vk::Extent3D",
                  "            p62_start, p62_steps: 0, host, offsets, extent: vk::Extent3D")
    for key,cmd,merged in (("REFERENCE","cmd","false"), ("MERGED","p3_cmd","true")):
        source = once(source, "// P62_"+key+"_DIRECT",
                      'self.p2_readback[f].as_mut().ok_or("P6.2 missing selected host slot")?'
                      f'.p62_copy(d, {cmd}, targets, (self.frame & 1) as usize, {merged})?;')
    source = once(source, '        save("constants.bin", &self.constants)?;', '''        save("constants.bin", &self.constants)?;
        let p62_extra = if let Some(start) = self.p62_start {
            if self.p62_steps != 2 || gpu.p2_worker {
                return Err(std::io::Error::other("P6.2 missing reference or merged planes"));
            }
            let plane = self.offsets[1] as usize;
            let size = start as usize + 10 * plane;
            let mapped = self.host.read(size);
            if mapped.len() != size {
                return Err(std::io::Error::other("P6.2 short host mapping"));
            }
            let planes = &mapped[start as usize..];
            let equal = planes[..5*plane] == planes[5*plane..];
            for (i, label) in ["direct", "shade", "highlight", "guide", "motion"].into_iter().enumerate() {
                for (j, kind) in ["full", "split"].into_iter().enumerate() {
                    let offset = plane * (j*5+i);
                    save(&format!("{kind}_{label}.bin"), &planes[offset..offset+plane])?;
                }
            }
            eprintln!("[p62-readback] game_frame={} trace_frame={} slot={slot} width={} rows={} planes=5 bytes={} equal={}",
                      self.game_frame, self.trace_frame, self.extent.width, self.extent.height,
                      planes.len(), equal as u8);
            format!(r#","direct_equal":{equal}"#)
        } else {
            String::new()
        };''')
    source = once(source, '"full_split_equal":{equal}}}"#', '"full_split_equal":{equal}{p62_extra}}}"#')
    return source + "\n" + (HERE / "audit.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    tree = tree.resolve()
    previous = ("stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4", "build/p4-scan",
                "build/p41", "build/p4next", "build/p5")
    dest = tree / "crates/render/src/trace.rs"
    if ((tree/".git").exists() or any(tree.is_relative_to(ROOT/name) for name in previous)
            or not dest.resolve().is_relative_to(tree)):
        raise ValueError("P6.2 readback requires an isolated disposable archive")
    dest.write_text(transformed(dest.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")


if __name__ == "__main__":
    from audit_check import main
    main()
