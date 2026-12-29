"""Install conservative worker EFB liveness after the P6.1 scene layer."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def transform(text):
    def once(key, replacement):
        nonlocal text
        if text.count(key) != 1:
            raise ValueError(f"unrecognized raster anchor {key[:100]!r}")
        text = text.replace(key, replacement)

    once("        let dead = if local_worker && !self.motion_on &&",
         """        let mut p61 = if local_worker && crate::renderer::p61_raster() {
            // Worker display copies have no reader. All other targets, cached
            // passes, extra attachments and visibility side effects are excluded.
            let eligible = !self.motion_on && !self.eye_pass && !self.vr_screen
                && self.ui_target.is_none() && self.color == Color::Eight
                && self.samples == vk::SampleCountFlags::TYPE_1
                && self.cover.is_empty() && !self.cover_dirty && self.eye_at==0
                && split.is_none() && !again && from==0 && keeping.is_none()
                && target.is_none() && !offscreen && !dump_this && peeks.is_empty()
                && self.efb_scale.iter().all(|v| v.is_finite() && *v>=1.);
            Some(P61Raster::count(frame,eligible))
        } else {None};
        // Without any explicit clear P4 could not discard a command either.
        let p61_fast = p61.as_ref().is_some_and(|p|p.eligible && p.clears==0);
        let mut dead = if local_worker && p61.as_ref().is_none_or(|p|p.clears!=0) && !self.motion_on &&""")
    key = "        let mut local_omitted = 0u32;"
    once(key, """        if let Some(p) = p61.as_mut() && p.clears!=0 {
            *p = P61Raster::plan(frame,&traced,self.efb_scale,self.efb_extent(),p.eligible,&mut dead);
        }
        let mut p61_discarded = 0u32;
""" + key)
    key = "                    // The interface is drawn over the upscaled picture, where there is one."
    once(key, """                    // Only the local copy of the raster command can change.
                    // This feeds the normal dynamic scissor cache as well.
                    let mut clipped;
                    let draw = if let Some(rect) = p61.as_ref().and_then(|p| p.clip.get(i)).copied().flatten() {
                        clipped = draw.clone();
                        clipped.state.scissor = rect;
                        &clipped
                    } else {draw};
""" + key)
    once("        traced: Traced,\n    ) -> Result<()> {", """        traced: Traced,
        p61_fast: Option<&mut u32>,
    ) -> Result<()> {""")
    once("was, (&frame.consts, blended), &mut bound, traced.get(i).copied().unwrap_or(Traced::No));",
         "was, (&frame.consts, blended), &mut bound, traced.get(i).copied().unwrap_or(Traced::No), None);")
    once("before, (&frame.consts, blended), &mut bound, traced.get(i).copied().unwrap_or(Traced::No))?;",
         """before, (&frame.consts, blended), &mut bound, traced.get(i).copied().unwrap_or(Traced::No),
                        p61_fast.then_some(&mut p61_discarded))?;""")
    once("""            d.cmd_draw_indexed(cmd, draw.index_count, 1, first_index, vertex_offset, 0);
            if let Some((key, pipeline)) = ceiling {""",
         """            // Preserve all state, including sampler/cache updates, descriptor
            // pushes and dynamic scissor state. This is after every early return.
            if let Some(omitted) = p61_fast
                && ceiling.is_none() && motion_pass.is_none() && cover.is_none()
                && P61Raster::no_effect(draw,traced)
            {
                *omitted += 1;
            } else {
                d.cmd_draw_indexed(cmd, draw.index_count, 1, first_index, vertex_offset, 0);
            }
            if let Some((key, pipeline)) = ceiling {""")
    once("""            let copies = frame.commands.iter().filter(|c| matches!(c,Command::CopyToTexture(_))).count();
            let reads = if first_time {frame.commands.iter().filter(|c| matches!(c,Command::ReadCopy(_))).count()} else {0};""",
         """            let copies = p61.as_ref().map_or_else(
                ||frame.commands.iter().filter(|c| matches!(c,Command::CopyToTexture(_))).count(),|p|p.copies);
            let reads = if first_time {p61.as_ref().map_or_else(
                ||frame.commands.iter().filter(|c| matches!(c,Command::ReadCopy(_))).count(),|p|p.reads)} else {0};""")
    key = '            crate::p66_emit!("[p4-raster] game_frame={}'
    once(key, """            if let Some(plan) = p61.as_mut() {
                local_omitted += p61_discarded;
                plan.no_write += p61_discarded;
                plan.log(frame.number,self.p2_draws+1,f,local_omitted,copies);
            }
""" + key)
    return text+"\n"+(HERE/"raster.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    file=(tree/"crates/render/src/renderer.rs").resolve()
    if not file.is_relative_to((HERE.parents[1]/"build/p61").resolve()):
        raise ValueError("P6.1 requires its own generated source tree")
    file.write_text(transform(file.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")
