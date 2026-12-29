"""Adapt only direct-light workgroup counts, using paired retired P6.7 GPU times."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"unknown P6.8 direct timing anchor {key[:100]!r}")
    return text.replace(key,value)


def bridge(text):
    text = once(text, "struct P44Plan {", "struct P44Plan {\n    p68_bands: P68BandChoice,")
    text = once(text, "struct P44Controller {", "struct P44Controller {\n    direct_bands: P68Bands,")
    key = "        let plan = P44Plan {"
    text = once(text,key,"""        let p68_bands = if s.p64 && crate::renderer::p68_bands() {
            self.direct_bands.advance(frame.trace,feedback,frame.audit,reset,crate::renderer::p67_segments())?
        } else {
            if self.direct_bands.seed != 0 { self.direct_bands = P68Bands::default(); }
            P68BandChoice::default()
        };
        let plan = P44Plan {
            p68_bands,""")
    key = """        }
        Ok(p.percent)"""
    text = once(text,key,"""            let choice = p.p68_bands;
            if choice.counts[0] != 0 {
                let [primary,worker] = choice.counts;
                let [pt,wt] = choice.times.unwrap_or([0.,0.]);
                crate::p66_emit!("[p68-plan] trace_frame={trace} game_frame={game} primary={primary} worker={worker} feedback={} used={} primary_us={pt:.6} worker_us={wt:.6} reset={}",
                    p.feedback,choice.times.is_some() as u8,choice.reset as u8);
            }
"""+key)
    return text+"\n"+(HERE/"bands.rs").read_text(encoding="utf-8")


def tracer(text):
    text = once(text, "if !matches!(segments,1|2|4|8|16) || width==0",
                "if !matches!(segments,1|2|4|8|16|32|64) || width==0")
    text = once(text, "for segments in [1,2,4,8,16] {", "for segments in [1,2,4,8,16,32,64] {")
    text = once(text, "Some(P67Direct::new(p3_worker,crate::renderer::p67_segments(),compact,",
                """Some(P67Direct::new(p3_worker,
                                    crate::p3_bridge::p68_segments(p3_worker,self.frame,scene.p2_game_frame)?,compact,""")
    # Reuse Timer's direct boundary indices. If no P6.6 or legacy profiling is
    # active, only two positions are reset/written/read. An already-enabled
    # full timer is read exactly once and also feeds its original consumer.
    text = once(text,"struct Timer {","struct Timer {\n    p68: [Option<(u64,u64)>; FRAMES_IN_FLIGHT],")
    text = once(text,"        Some(Timer {","        Some(Timer {\n            p68: [None; FRAMES_IN_FLIGHT],")
    text = once(text,"if !legacy && !crate::renderer::p66_requested() { return None; }",
                "if !legacy && !crate::renderer::p66_requested() && !crate::renderer::p68_bands() { return None; }")
    key = """        if !self.active { return; }
        let first = (f * TIMER_MARKS) as u32;"""
    text = once(text,key,"""        let first = (f * TIMER_MARKS) as u32;
        if !self.active {
            if self.p68[f].is_some() {
                unsafe { d.cmd_reset_query_pool(cmd,self.pool,first+5,2) };
            }
            return;
        }""")
    key = """        if !self.active { return; }
        unsafe { d.cmd_write_timestamp2(cmd,"""
    text = once(text,key,"""        if !self.active && !(self.p68[f].is_some() && matches!(n,5|6)) { return; }
        unsafe { d.cmd_write_timestamp2(cmd,""")
    key = "        let p66 = crate::renderer::p66_enabled();"
    text = once(text,key,"""        let p68_time = p3_active && crate::renderer::p68_bands() && p62_enabled();
        if p68_time && self.timer.is_none() {
            // A benchmark may enable dynamic bands after a disabled stage.
            self.timer = Some(Timer::new(gpu).ok_or("P6.8 direct timer unavailable")?);
        }
"""+key)
    key = "            t.active = t.legacy || p66;"
    text = once(text,key,key+"""
            t.p68[f] = p68_time.then_some((self.frame,scene.p2_game_frame));""")
    key = "        let Some(tag) = self.p66[slot].take() else { return Ok(()) };"
    text = once(text,key,"""        let p68_tag = self.p68[slot].take();
        if let Some((trace,game)) = p68_tag && self.p66[slot].is_none() {
            let first = (slot*TIMER_MARKS) as u32;
            let pair = if std::mem::take(&mut self.written[slot]) {
                let mut data = [0u64; TIMER_MARKS];
                unsafe {
                    gpu.device.get_query_pool_results(self.pool,first,&mut data,vk::QueryResultFlags::TYPE_64)
                }.map_err(vk_err("read retired P6.8 legacy timer"))?;
                self.taken.push((self.way[slot],std::array::from_fn(|i|
                    data[i+1].wrapping_sub(data[i]) as f64 * self.period / 1e3)));
                [data[5],data[6]]
            } else {
                let mut data = [0u64;2];
                unsafe {
                    gpu.device.get_query_pool_results(self.pool,first+5,&mut data,vk::QueryResultFlags::TYPE_64)
                }.map_err(vk_err("read retired P6.8 direct timer"))?;
                data
            };
            crate::p3_bridge::p68_direct_time(gpu,trace,game,slot,pair)?;
        }
"""+key)
    key = "        for value in &mut data[..marks] { *value &= mask; }"
    text = once(text,key,key+"""
        if let Some((trace,game)) = p68_tag {
            if tag.trace != trace || tag.game != game || tag.probe != 0 {
                return Err("P6.8 mismatched or diagnostic-only direct timer".into());
            }
            crate::p3_bridge::p68_direct_time(gpu,trace,game,slot,[data[5],data[6]])?;
        }""")
    return text


def patch(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    source = tree/"crates/render/src"
    files = {source/"p3_bridge.rs":bridge,source/"trace.rs":tracer}
    if (tree/".git").exists() or any(not f.resolve().is_relative_to(tree) for f in files) or any(
        tree.is_relative_to(root/p) for p in ("upstream","stock")) or (
            tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p68")):
        raise ValueError("use a private P6.8 source archive")
    outputs = {f:fn(f.read_text(encoding="utf-8")) for f,fn in files.items()}
    for path, data in outputs.items():
        path.write_text(data,encoding="utf-8",newline="\n")
