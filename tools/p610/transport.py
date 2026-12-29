"""Install optional lossless bounce packets into the P6.8 host-import bridge."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def transform(text):
    def replace(key, value):
        nonlocal text
        if text.count(key) != 1:
            raise ValueError(f"P6.10 transport expected one anchor: {key!r}")
        text = text.replace(key, value)

    def after(key, extra):
        replace(key,key+"\n"+extra)

    after("struct End {","    codec: Option<P610Codec>,")
    after("        let mut ep = Self {","            codec: None,")
    after("struct Region {","    p610_storage: bool,")
    replace("""    fn new(worker: &End, primary: &End, size: u64) -> Result<Self> {
        let x = Imported::new(worker, size, B::TRANSFER_DST)?;""",
            """    fn new(worker: &End, primary: &End, size: u64, p610_storage: bool) -> Result<Self> {
        let write = if p610_storage { B::TRANSFER_DST | B::STORAGE_BUFFER } else { B::TRANSFER_DST };
        let x = Imported::new(worker, size, write)?;""")
    after("            _pages: pages,", "            p610_storage,")

    # The producer and consumer must agree before signaling the prefix gate,
    # as well as when validating each band. Never silently reinterpret a slot.
    after("struct Pending {","    p610: bool,\n    p610_hybrid: bool,")
    after("    let prefix = early && i == COUNT;","""    let p610 = p610_active();
    let packed = p610 && !prefix;""")
    after("        state.pending = Some(Pending {","            p610,\n            p610_hybrid: crate::renderer::p610_hybrid(),")
    after("        || pending.early != early", "        || pending.p610 != p610\n        || pending.p610_hybrid != crate::renderer::p610_hybrid()")
    replace("if parent.key != key || parent.early != crate::renderer::p63_enabled()",
            "if parent.key != key || parent.p610 != p610_active() || parent.p610_hybrid != crate::renderer::p610_hybrid() || parent.early != crate::renderer::p63_enabled()")
    replace("    if pending.key != key || pending.early != early || pending.planes != planes",
            """    let p610 = p610_active();
    if pending.key != key || pending.p610 != p610 || pending.p610_hybrid != crate::renderer::p610_hybrid()
        || pending.early != early || pending.planes != planes""")

    # The host region and the command buffers have different slot lifetimes.
    # Grow or replace a legacy region only after the previous consume fence.
    replace("    let size = p62_bytes(key.width, rows, reserve);",
            """    let size = if packed { p610_capacity(key.width, rows)? }
        else { p62_bytes(key.width, rows, reserve) };""")
    replace("""    if storage.as_ref().is_none_or(|r| r.capacity < size) {
        *storage = Some(Region::new(&state.worker, &state.primary, size)?);""",
            """    if storage.as_ref().is_none_or(|r| r.capacity < size || (packed && !r.p610_storage)) {
        if packed { p610_check_import(gpu, size)?; }
        *storage = Some(Region::new(&state.worker, &state.primary, size, packed)?);""")
    after("    let active=worker.dma.active(f,key)?;", """    let counter = if packed {
        if !active || payload.len()!=2 || !region.p610_storage {
            return Err("P6.10 missing worker DMA or storage import".into());
        }
        let codec = P610Codec::get(&mut worker.codec,gpu)?;
        Some(codec.encode(gpu,cmd,f,i,payload,band,key.width,region.out.buffer,region.capacity)?)
    } else { None };""")
    replace("    worker.copy(transfer,payload,region.out.buffer,band,key.width,true);",
            """    if let Some(counter) = counter {
        // The DMA gate waits on the packing dispatch. Both header words
        // are overwritten even when a slot held an uncompressed image.
        unsafe {
            worker.d.cmd_copy_buffer(transfer,counter,region.out.buffer,
                &[vk::BufferCopy {src_offset:0,dst_offset:0,size:4}]);
            worker.d.cmd_fill_buffer(transfer,region.out.buffer,4,4,0);
        }
        if pending.p610_hybrid {
            // The encoding dispatch reserves the first n payload entries.
            // The DMA queue fills these from the original local plane.
            let n = u64::from(key.width)*u64::from(band.1-band.0);
            let around = worker.codec.as_ref().ok_or("P6.10 missing hybrid codec")?.around(f,i)?;
            let rect = vk::BufferCopy {src_offset:0, dst_offset:p610_bytes(n,0)?, size:n*8};
            unsafe { worker.d.cmd_copy_buffer(transfer,around,region.out.buffer,&[rect]); }
        }
    } else {
        worker.copy(transfer,payload,region.out.buffer,band,key.width,true);
    }""")

    # The master checks worst-case capacity before touching its command.
    replace("        if !state.worker.pending[base + i]", """        let packed = p610 && i != COUNT;
        let required = if packed { p610_capacity(key.width,band.1-band.0)? } else { packet_bytes };
        if !state.worker.pending[base + i]""")
    replace(".is_none_or(|r| r.capacity < packet_bytes)",
            ".is_none_or(|r| r.capacity < required || (packed && !r.p610_storage))")
    after("    let active=master.dma.active(f,key)?;", """    if p610 && (!active || planes != 3) {
        return Err("P6.10 requires early direct and dedicated reception".into());
    }
    let mut wire = [(0u64,0u64);COUNT];""")
    # Preserve the uncompressed/direct ordering. For a packed band the
    # producer wait must move BEFORE recording the variable-length copy.
    wait = """        let begin = master.p66.tick();
        ready+=state.worker.wait(index)?;
        master.p66.waits[p63_order(early,i)] = [begin, master.p66.tick()];"""
    replace(wait,"""        if !packed {
            let begin = master.p66.tick();
            ready+=state.worker.wait(index)?;
            master.p66.waits[p63_order(early,i)] = [begin, master.p66.tick()];
        }""")
    after('        let region = state.slots[index].as_ref().ok_or("P3 missing import")?;',
          """        let packed = p610 && i != COUNT;
        if packed {
            let begin = master.p66.tick();
            ready+=state.worker.wait(index)?;
            master.p66.waits[p63_order(early,i)] = [begin, master.p66.tick()];
            let n = u64::from(key.width)*u64::from(band.1-band.0);
            wire[i] = region.p610_header(n,pending.p610_hybrid)?;
        }""")
    replace("        master.copy(copy,payload,region.input.buffer,band,key.width,false);",
            """        if packed {
            P610Codec::get(&mut master.codec,gpu)?
                .receive(gpu,copy,f,i,region.input.buffer,wire[i].1,region.capacity)?;
        } else {
            master.copy(copy,payload,region.input.buffer,band,key.width,false);
        }""")
    # The original join and continuation memory barrier order the imported
    # data before decoding. The codec orders its final image writes.
    replace("    let elapsed = start.elapsed();\n    let consume = pending.consume;",
            """    if p610 {
        let codec = P610Codec::get(&mut master.codec,gpu)?;
        for (i,&band) in bands.iter().enumerate() {
            codec.decode(gpu,next,f,i,&images[..2],band,key.width)?;
        }
    }
    let elapsed = start.elapsed();
    let consume = pending.consume;
    if p610 {
        for (i,&(lo,hi)) in bands.iter().enumerate() {
            let (count, actual) = wire[i];
            let raw = p62_bytes(key.width,hi-lo,2);
            crate::p66_emit!(
                "[p610-wire] trace_frame={} game_frame={} band={i} lo={lo} hi={hi} width={} count={count} raw={raw} bytes={actual}",
                key.trace,key.game,key.width
            );
        }
    }""")
    return text+"\n"+(HERE/"transport.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    bridge = (tree/"crates/render/src/p3_bridge.rs").resolve()
    if not bridge.is_relative_to(tree.resolve()) or not bridge.is_relative_to((HERE.parents[1]/"build/p610").resolve()):
        raise ValueError("P6.10 requires an isolated copy")
    output = transform(bridge.read_text(encoding="utf-8"))
    bridge.write_text(output,encoding="utf-8",newline="\n")
