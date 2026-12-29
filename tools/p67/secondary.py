"""Split only the owned P3 bounce dispatch. Keep every DMA and timing boundary."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"unknown P6.7 secondary anchor {key[:95]!r}")
    return text.replace(key,value)


def instrument(text):
    anchor = "                        let dispatch_band = |cb: vk::CommandBuffer, lo: u32, hi: u32| {"
    text = once(text,anchor,"""                        let mut p67_secondary = if p67.is_some() {
                            let logical = if p3_worker { bands.len() as u32 } else { 1 };
                            let (lo,hi) = if p3_worker { (worker_lo,worker_hi) } else { (master_lo,master_hi) };
                            Some(P67Secondary::new(crate::renderer::p67_secondary(),logical,lo,hi)?)
                        } else { None };
                        let mut dispatch_band = |cb: vk::CommandBuffer, lo: u32, hi: u32| {""")
    anchor = """                            d.cmd_push_constants(cb, layout, vk::ShaderStageFlags::COMPUTE,
                                std::mem::offset_of!(Constants, corners) as u32, &p2_bounds(lo, hi));
                            d.cmd_dispatch(cb, width.div_ceil(8), (hi-lo).div_ceil(8), 1);"""
    text = once(text,anchor,"""                            let launch = |lo:u32, hi:u32| {
                                d.cmd_push_constants(cb, layout, vk::ShaderStageFlags::COMPUTE,
                                    std::mem::offset_of!(Constants, corners) as u32, &p2_bounds(lo, hi));
                                d.cmd_dispatch(cb, width.div_ceil(8), (hi-lo).div_ceil(8), 1);
                            };
                            if let Some(job) = p67_secondary.as_mut() {
                                job.dispatch(lo,hi,launch);
                            } else {
                                launch(lo,hi);
                            }""")
    anchor = '                        crate::p66_emit!("[p3-dispatch] worker={}'
    text = once(text,anchor,"""                        if let Some(job) = p67_secondary.as_ref() {
                            job.finish(key.trace,key.game,p3_worker,f)?;
                        }
"""+anchor)
    return text+"\n"+(HERE/"secondary.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    tree = tree.resolve()
    file = (tree/"crates/render/src/trace.rs").resolve()
    root = HERE.parents[1]
    if (tree/".git").exists() or not file.is_relative_to(tree) or any(
        tree.is_relative_to(root/p) for p in ("upstream","stock")) or (
            tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p67")):
        raise ValueError("use a private P6.7 source archive")
    file.write_text(instrument(file.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")
