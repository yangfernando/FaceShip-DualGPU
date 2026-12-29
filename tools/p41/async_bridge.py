"""Extend the generated P3 bridge in a private P4.1 tree, after P4 telemetry."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"P4.1 bridge expected unique anchor {key[:80]!r}")
    return text.replace(key, value)


def replace_span(text, first, last, value):
    if text.count(first) != 1 or text.count(last) != 1:
        raise ValueError("P4.1 transport boundaries changed")
    return text[:text.index(first)] + value + text[text.index(last):]


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    target = tree/"crates/render/src/p3_bridge.rs"
    if ((tree/".git").exists() or not target.resolve().is_relative_to(tree) or
            any(tree.is_relative_to(root/name) for name in
                ("stock","upstream","build/p0","build/p2","build/p3","build/p4","build/p4-scan"))):
        raise ValueError("P4.1 requires its own generated tree")
    s = target.read_text(encoding="utf-8")
    if "crate::trace::p4_sample" not in s or "struct Dma {" in s:
        raise ValueError("Apply async_bridge after the frozen-frame telemetry patch")
    s = once(s, "struct End {", "struct End {\n    dma: Dma,")
    s = once(s, "        let pool = unsafe {", """        let dma = Dma::new(gpu)?;
        let pool = unsafe {""")
    s = once(s, "        let mut ep = Self {", "        let mut ep = Self {\n            dma,")
    # Staging buffers can migrate between families on each card when a fixed
    # trial changes mode. Both devices still have independent Vulkan buffers.
    s = once(s, "let info = vk::BufferCreateInfo::default()", """let families = [ep.dma.graphics_family, ep.dma.family];
        let info = vk::BufferCreateInfo::default()
            .sharing_mode(vk::SharingMode::CONCURRENT)
            .queue_family_indices(&families)""")
    # An error may follow submission on either queue, including before the join.
    # Fence both queue tails even if no outer renderer fence was submitted.
    s = once(s, "    fn drain(&self) -> Result<()> {", """    fn drain(&self) -> Result<()> {
        self.drain_queue(self.dma.queue)?;
        self.drain_queue(self.queue)
    }
    fn drain_queue(&self,queue:vk::Queue) -> Result<()> {""")
    s = once(s, ".queue_submit2(self.queue, &[vk::SubmitInfo2::default()], fence)",
             ".queue_submit2(queue, &[vk::SubmitInfo2::default()], fence)")
    s = replace_span(s, "    worker.barrier(\n        cmd,\n        S::COMPUTE_SHADER,", "    pending.exported += 1;", """
    let active=worker.dma.active(f,key)?;
    let transfer=if active {
        worker.p41_submit(worker.queue,Some(cmd),None,None,Some(worker.dma.gate(f,i)))?;
        worker.dma.begin(f,i)?
    } else {
        worker.barrier(cmd,S::COMPUTE_SHADER,A::SHADER_WRITE,S::ALL_TRANSFER,A::TRANSFER_READ);
        cmd
    };
    worker.dma.copy_mark(transfer,f,i,false);
    worker.copy(transfer,images,region.out.buffer,band,key.width,true);
    worker.dma.copy_mark(transfer,f,i,true);
    worker.barrier(transfer,S::ALL_TRANSFER,A::TRANSFER_WRITE,S::HOST,A::HOST_READ);
    if active {
        let last=i+1==bands.len();
        worker.p41_submit(worker.dma.queue,Some(transfer),Some(index),
            Some(worker.dma.gate(f,i)),last.then(||worker.dma.join(f)))?;
        if last { worker.p41_join(f)?; }
    } else {
        worker.submit(cmd,Some(index))?;
    }
""")
    s = once(s, "    master.submit(cmd, None)?;", """    let active=master.dma.active(f,key)?;
    master.submit(cmd, None)?;""")
    s = once(s, "        let copy = master.begin(f, i)?;",
             "        let copy = if active {master.dma.begin(f,i)?} else {master.begin(f,i)?};")
    s = replace_span(s, "        master.barrier(\n            copy,", "        bytes += key.bytes(band);", """
        if active {
            master.barrier(copy,S::HOST,A::HOST_WRITE,S::ALL_TRANSFER,A::TRANSFER_READ);
        } else {
            master.barrier(copy,S::HOST|S::ALL_COMMANDS,A::HOST_WRITE|A::MEMORY_WRITE,
                S::ALL_TRANSFER,A::TRANSFER_READ|A::TRANSFER_WRITE);
        }
        master.dma.copy_mark(copy,f,i,false);
        master.copy(copy,images,region.input.buffer,band,key.width,false);
        master.dma.copy_mark(copy,f,i,true);
        ready+=state.worker.wait(index)?;
        if active {
            master.p41_submit(master.dma.queue,Some(copy),Some(index),
                (i==0).then(||master.dma.gate(f,0)),
                (i+1==bands.len()).then(||master.dma.join(f)))?;
        } else {
            master.submit(copy,Some(index))?;
        }
""")
    s = once(s, "    let next = master.begin(f, bands.len())?;", """
    if active { master.p41_join(f)?; }
    // The local bounce runs in the last reserved graphics buffer. The
    // continuation must be a different buffer until the outer fence retires.
    let next = master.begin(f,if active {0} else {bands.len()})?;""")
    target.write_text(s+"\n"+(HERE/"async_bridge.rs").read_text(encoding="utf-8"),
                      encoding="utf-8",newline="\n")
