"""Re-run the unchanged cs_direct once in each non-audit frozen diagnostic draw."""
from pathlib import Path

from gpu import once, trace_file

HERE = Path(__file__).resolve().parent


def instrument(text):
    text = once(text, "struct P66Stamp {", "struct P66Stamp {\n    probe: u32,")
    text = once(text, ".query_count((TIMER_MARKS * FRAMES_IN_FLIGHT) as u32);",
                ".query_count(((TIMER_MARKS + 2*usize::from(crate::renderer::p66_requested())) * FRAMES_IN_FLIGHT) as u32);")
    start = "        let p66 = crate::renderer::p66_enabled();"
    text = once(text,start,start+"""
        let mut p66_probe = 0u32;
        let p66_pool = self.timer.as_ref().map(|t| t.pool);""")
    text = once(text, "                t.p66[f] = Some(P66Stamp {", """                if fixed.is_some() && p3_active && !gpu.p2_worker && !audit && p62_enabled() {
                    p66_probe = crate::renderer::p66_probe();
                    if p66_probe > 3 { return Err("invalid P6.6 probe".into()); }
                }
                t.p66[f] = Some(P66Stamp {
                    probe:p66_probe,""")
    bind = """                    if !p3_worker {
                        d.cmd_bind_pipeline(cmd,vk::PipelineBindPoint::COMPUTE,direct);
"""
    text = once(text,bind,bind+(HERE/"gpu_probe_dispatch.rs").read_text(encoding="utf-8"))
    anchor = "        for value in &mut data[..marks] { *value &= mask; }"
    text = once(text,anchor,anchor+"""
        if tag.probe != 0 {
            self.p66_probe_retire(gpu, slot, tag, data[5], data[6], mask)?;
        }""")
    return text+"\n"+(HERE/"gpu_probe.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    file = trace_file(tree)
    source = instrument(file.read_text(encoding="utf-8"))
    file.write_text(source,encoding="utf-8",newline="\n")
