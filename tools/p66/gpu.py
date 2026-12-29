"""Use the existing tracer clock boundaries for dual-GPU diagnostics."""
import math
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
PASSES = ("corners","blas","tlas","materials","sky","direct","layer","bounce_join",
          "temporal","filter0","filter1","filter2","filter3","finish")
KEYS = set("trace_frame game_frame worker pci slot seq block draw bits period_ns marks ticks "
           "width rows rate paths bounces layer denoise audit".split())


def parse(line: str):
    """Unwrap only one device's valid low bits. Durations include barriers."""
    kind, *items = line.split()
    if kind != "[p66-gpu]":
        raise ValueError("not a P6.6 GPU line")
    row = {}
    for token in items:
        key, sep, value = token.partition("=")
        if not sep or key not in KEYS or key in row:
            raise ValueError(f"unexpected GPU tag {token}")
        if key == "ticks":
            value = [int(x) for x in value.split(",")]
        elif key == "period_ns":
            value = float(value)
        elif key != "pci":
            if not (value.isascii() and value.isdigit()):
                raise ValueError(f"invalid GPU integer {token}")
            value = int(value)
        row[key] = value
    if row.keys() != KEYS:
        raise ValueError("incomplete GPU tag")
    worker, bits, ns = row["worker"], row["bits"], row["period_ns"]
    ticks = row["ticks"]
    if not (worker in (0,1) and 1 <= bits <= 64 and math.isfinite(ns) and 0 < ns <= 1e6
            and len(ticks) == row["marks"] == (9 if worker else 15)
            and all(0 <= t < 1<<bits for t in ticks)
            and re.fullmatch(r"[a-fA-F0-9]{2}:[a-fA-F0-9]{2}\.[0-7]",row["pci"])
            and row["slot"] < 3 and row["trace_frame"] and row["rows"] and row["width"]
            and row["paths"] and row["bounces"] and row["rate"] in (1,2)
            and row["block"]<=3 and (row["seq"] or not (row["block"] or row["draw"]))
            and all(row[k] in (0,1) for k in ("layer","denoise","audit"))
            and not (worker and row["denoise"])):
        raise ValueError("invalid GPU tag")
    spans = [(b-a) % (1<<bits) for a,b in zip(ticks,ticks[1:])]
    if not 0 < sum(spans) < 1<<(bits-1) or sum(spans)*ns >= 1e10:
        raise ValueError("invalid GPU timestamp order")
    row["times_us"] = dict.fromkeys(PASSES,0.0)
    row["times_us"].update(zip(PASSES,(x*ns/1000 for x in spans)))
    return row


def trace_file(tree: Path):
    tree = tree.resolve()
    root = HERE.parents[1]
    file = (tree/"crates/render/src/trace.rs").resolve()
    if ((tree/".git").exists() or not file.is_relative_to(tree)
        or any(tree.is_relative_to(root/p) for p in ("stock","upstream"))
        or tree.is_relative_to(root/"build") and not tree.is_relative_to(root/"build/p66")):
        raise ValueError("P6.6 requires an isolated source archive")
    return file


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"expected exactly one GPU anchor {key[:80]!r}")
    return text.replace(key,value)


def instrument(text):
    text = once(text, "struct Timer {", """struct Timer {
    p66: [Option<P66Stamp>; FRAMES_IN_FLIGHT],
    legacy: bool,
    active: bool,""")
    text = once(text, '        std::env::var_os("SB4_TRACE_TIMER")?;', '''        let legacy = std::env::var_os("SB4_TRACE_TIMER").is_some()
            && !(crate::p3_bridge::enabled() && gpu.p2_worker);
        if !legacy && !crate::renderer::p66_requested() { return None; }''')
    text = once(text, "        Some(Timer {", """        Some(Timer {
            p66: [None; FRAMES_IN_FLIGHT], legacy, active: legacy,""")
    text = once(text, "        if self.cycle.is_empty() {", "        if !self.legacy || self.cycle.is_empty() {")
    text = once(text, "timer: if crate::p3_bridge::enabled() && gpu.p2_worker { None } else { Timer::new(gpu) },",
                "timer: Timer::new(gpu),")
    for method in ("begin","mark"):
        start = text.index("    fn "+method+"(",text.index("impl Timer {"))
        at = text.index("\n",start)
        text = text[:at]+"\n        if !self.active { return; }"+text[at:]
    # P6.6 reads the primary marks exactly once, then feeds the legacy
    # median accumulator with those same ticks.
    text = once(text, "            if self.taken.len() >= 240 * self.cycle.len().max(1) {",
                "        }\n        if self.legacy {\n            if self.taken.len() >= 240 * self.cycle.len().max(1) {")
    text = once(text, "        if n == TIMER_MARKS - 1 {", """        if let Some(tag) = self.p66[f].as_mut() {
            tag.next = if tag.next == n { n+1 } else { usize::MAX };
        }
        if n == TIMER_MARKS - 1 {""")
    text = once(text,"        self.p2_retire(gpu, f)?;", """        if let Some(t) = self.timer.as_mut() { t.p66_retire(gpu, f)?; }
        self.p2_retire(gpu, f)?;""")
    text = once(text,"        let mut p3_cmd = cmd;", """        let p66 = crate::renderer::p66_enabled();
        if let Some(t) = self.timer.as_mut() {
            t.active = t.legacy || p66;
            if p66 {
                let fixed = self.p4.as_ref().and_then(|p| p.pending[f]);
                if fixed.is_some() != p4_index.is_some() || fixed.is_some_and(|tag| tag.trace != self.frame) {
                    return Err("P6.6 GPU timer lost fixed replay tag".into());
                }
                let audit = (p2_percent != 0 && p2_selected(scene.p2_game_frame)?)
                    || fixed.is_some_and(|p| p4_audit(p.block,p.draw,false));
                t.p66[f] = Some(P66Stamp {
                    trace:self.frame,game:scene.p2_game_frame,fixed,
                    shape:[constants.width,constants.height,constants.rate,constants.paths,constants.bounces],
                    layer:!local_worker(gpu) && scene.parts[SEE_THROUGH]>0,
                    denoise:!p3_worker && options.denoise && targets.history.is_some(),audit,
                    expected:if p3_worker { 9 } else { TIMER_MARKS }, next:0,
                });
            }
        } else if p66 {
            return Err("P6.6 GPU query pool unavailable".into());
        }
        let mut p3_cmd = cmd;""")
    text = once(text,"    pub fn p2_flush(&mut self, gpu: &Gpu) {", """    pub fn p2_flush(&mut self, gpu: &Gpu) {
        if let Some(t) = self.timer.as_mut() {
            for f in 0..FRAMES_IN_FLIGHT {
                if let Err(e) = t.p66_retire(gpu, f) { eprintln!("[p66-error] {e}"); }
            }
        }""")
    text = once(text,"    pub(crate) fn p4_stage_end(&mut self, gpu: &Gpu) -> Result<()> {", """    pub(crate) fn p4_stage_end(&mut self, gpu: &Gpu) -> Result<()> {
        if let Some(t) = self.timer.as_mut() {
            for f in 0..FRAMES_IN_FLIGHT { t.p66_retire(gpu, f)?; }
        }""")
    return text+"\n"+(HERE/"gpu.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    file = trace_file(tree)
    file.write_text(instrument(file.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")
