"""Use primary join timestamps to balance the P6.3 dual-GPU work split."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def patch(tree: Path):
    root = HERE.parents[1]
    tree = tree.resolve()
    bridge = (tree / "crates/render/src/p3_bridge.rs").resolve()
    if not bridge.is_relative_to(tree) or (tree / ".git").exists() or any(
        tree.is_relative_to(root / p) for p in (
            "stock", "upstream", "build/p0", "build/p2", "build/p3", "build/p4",
            "build/p4-scan", "build/p41", "build/p4next", "build/p5",
            "build/p62", "build/p63",
        )
    ):
        raise ValueError("P6.4 requires a disposable source copy")
    src = bridge.read_text(encoding="utf-8")

    def replace(before, after):
        nonlocal src
        if src.count(before) != 1:
            raise ValueError(f"P6.4 expected a single occurrence of {before!r}")
        src = src.replace(before, after)

    replace("""    static VALUE: OnceLock<bool> = OnceLock::new();
    *VALUE.get_or_init(|| std::env::var("SB4_ADAPTIVE").as_deref() == Ok("1"))""",
            "    crate::renderer::p64_adaptive()")
    replace("struct P44Shape {", "struct P44Shape {\n    p64: bool,")
    replace("    let shape = P44Shape {",
            "    let shape = P44Shape {\n        p64: crate::renderer::p64_enabled(),")
    replace("            shape: P44Shape {", "            shape: P44Shape {\n                p64: false,")
    replace("struct P44Sample {", "struct P44Sample {\n    primary_gap: Option<f64>,")
    replace("        P44Sample {\n            timing:", "        P44Sample {\n            primary_gap: None,\n            timing:")
    replace("struct P44Controller {", """struct P44Controller {
    filter: P64Filter,
    decision: P64Decision,""")
    replace("            self.pending.clear();\n            self.filtered = s.base as f64;",
            """            self.pending.clear();
            self.filter = P64Filter::default();
            self.filtered = s.base as f64;""")
    # Both slices were read after slot retirement, validated non-empty and
    # masked in p41_time. The last copy belongs to the last bounce band.
    replace("            p44_dma(self.worker, tag.key, tag.mode, bounce_us, total_copy_us, total_overlap_us);",
            """            let gap = (!self.worker && p41_async(tag.mode, false)).then(|| {
                p64_gap(copy[copy.len()-1], bounce[bounce.len()-1], self.bits, self.period)
            });
            p44_dma(self.worker, tag.key, tag.mode, bounce_us, total_copy_us, total_overlap_us, gap);""")
    replace("fn p44_dma(worker: bool, key: Key, mode: u32, bounce: f64, copy: f64, overlap: f64)",
            "fn p44_dma(worker: bool, key: Key, mode: u32, bounce: f64, copy: f64, overlap: f64, gap: Option<f64>)")
    replace("                sample.dma[worker as usize] = Some((bounce, copy, overlap));",
            """                if !worker { sample.primary_gap = gap; }
                sample.dma[worker as usize] = Some((bounce, copy, overlap));""")
    begin = src.index("        let sample = self\n            .pending")
    end = src.index("        let split = (height * percent / 100)", begin)
    original = src[begin:end]
    replace(original, """        self.decision = P64Decision::default();
        if s.p64 {
            let sample = self.pending.iter().rev().find_map(|(&t, (plan, values))| {
                if frame.audit || t < self.last_change || t >= frame.trace
                    || plan.percent != percent || plan.frame.audit || plan.frame.shape != s
                {
                    return None;
                }
                Some((t, values.durations()?, values.p64_input(plan.percent, s.flip)?))
            });
            if let Some((t, times, mut input)) = sample {
                feedback = t;
                (primary_us, worker_us, tail_us) = times;
                input.step = self.filter.advance(&mut self.filtered, input, s.base,
                    frame.trace - self.last_change);
                if input.step != 0 {
                    percent = (percent as i32 + input.step) as u32;
                    self.last_change = frame.trace;
                }
                self.decision = input;
                self.pending.retain(|&serial, _| serial > t);
            }
        } else {
""" + "".join("    " + line for line in original.splitlines(keepends=True)) + "        }\n")
    anchor = "                state.epoch,u8::from(p.reset),p.feedback,p.primary_us,p.worker_us,p.tail_us,state.filtered);"
    replace(anchor, anchor + """
            if shape.p64 {
                let d = state.decision;
                eprintln!("[p64-plan] trace_frame={trace} game_frame={game} epoch={} reset={} percent={} split_y={} feedback={} source_percent={} gap_us={:.6} error_pp={:.6} filtered={:.6} step={} cut={} audit={} resources={resources} guard_us={:.6}",
                    state.epoch, u8::from(p.reset), p.percent, p.split, p.feedback,
                    d.source_percent, d.gap_us, d.error_pp, state.filtered, d.step,
                    u8::from(cut), u8::from(audit), d.guard_us);
            }""")
    src += "\n" + (HERE / "controller.rs").read_text(encoding="utf-8")
    bridge.write_text(src, encoding="utf-8", newline="\n")
