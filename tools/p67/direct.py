"""Layer workgroup-aligned direct lighting bands over the P6.6 renderer."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"unknown P6.7 trace anchor {key[:100]!r}")
    return text.replace(key,value)


def instrument(text):
    anchor = "        let info = vk::ComputePipelineCreateInfo::default().stage(stage).layout(layout);"
    text = once(text,anchor,anchor+"""
        let info = if crate::renderer::p67_requested() &&
                      (name == c"cs_direct" || name == c"cs_worker_direct") {
            info.flags(vk::PipelineCreateFlags::DISPATCH_BASE)
        } else { info };""")
    anchor = "            let [mut direct, bounce, layer, pick, fix] = pipelines;"
    text = once(text,anchor,"""            let mut p67 = if p62_active && crate::renderer::p67_requested() {
                let compact = crate::renderer::p67_compact();
                if compact { return Err("P6.7 compact shader not installed".into()); }
                Some(P67Direct::new(p3_worker,crate::renderer::p67_segments(),compact,
                                    extent.width,rows,p62_lo,p62_hi)?)
            } else { None };
"""+anchor)
    anchor = """                        d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);
                        memory_barrier(compute_to_compute);
                        push(self.layout,constant_bytes);
                        mark(6);"""
    text = once(text,anchor,"""                        if let Some(job) = p67.as_mut() {
                            job.dense(d,cmd);
                        } else {
                            d.cmd_dispatch(cmd,extent.width.div_ceil(8),rows.div_ceil(8),1);
                        }
                        memory_barrier(compute_to_compute);
                        push(self.layout,constant_bytes);
                        mark(6);""")
    anchor = "                        d.cmd_dispatch(cmd,w.div_ceil(8),h.div_ceil(8),1);"
    text = once(text,anchor,"""                        if let Some(job) = p67.as_mut() {
                            if sparse == 0 {
                                if (job.lo,job.hi,job.width) != (r.lo,r.hi,w) || job.sparse != r.sparse {
                                    return Err("P6.7 worker direct coverage changed".into());
                                }
                                job.dense(d,cmd);
                            } else {
                                d.cmd_dispatch(cmd,w.div_ceil(8),h.div_ceil(8),1);
                                job.extra += 1;
                            }
                        } else {
                            d.cmd_dispatch(cmd,w.div_ceil(8),h.div_ceil(8),1);
                        }""")
    anchor = "                if n == 1 && local {"
    text = once(text,anchor,"""                if n == 1 && let Some(job) = &p67 {
                    job.finish(self.frame,scene.p2_game_frame,f,p62_audit)?;
                }
"""+anchor)
    return text+"\n"+(HERE/"direct.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    tree = tree.resolve()
    file = (tree/"crates/render/src/trace.rs").resolve()
    root = HERE.parents[1]
    if (tree/".git").exists() or not file.is_relative_to(tree) or any(
        tree.is_relative_to(root/p) for p in ("upstream","stock")) or (
            tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p67")):
        raise ValueError("use a private P6.7 source archive")
    file.write_text(instrument(file.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")
