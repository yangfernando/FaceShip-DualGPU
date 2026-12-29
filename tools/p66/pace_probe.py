"""Temporary A/B probe for the native window's existing frame-start policy.

SB4_P66_PACE=observe records actual scheduling. immediate only bypasses the
start-time lead for a due, behind, interpolating live frame. It never changes
the guest clock, the previous-frame redraw rules or the presentation cap.
No other P6.6 hook or setting is necessary.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def parse(line: str) -> dict:
    if not line.startswith("[p66-pace] "):
        return {}
    r = dict(tag="p66-pace")
    for token in line.split()[1:]:
        name, sep, value = token.partition("=")
        if not sep or name in r or not value:
            raise ValueError(f"invalid pace field {token}")
        r[name] = value if name=="mode" else int(value)
    if r["mode"] not in ("observe","immediate") or any(r[k] not in (0,1) for k in
            ("behind","interpolating","fast","fixed","frozen","due","eligible","split",
             "modal","minimized","show","vr")):
        raise ValueError("invalid pace mode or flag")
    eligible = r["behind"] and r["interpolating"] and r["due"] and not any(
        r[k] for k in ("fast","fixed","frozen","vr"))
    applied = 0 if eligible and r["mode"]=="immediate" else r["planned_us"]
    if (r["eligible"]!=int(eligible) or r["applied_us"]!=applied or
            min(r[k] for k in ("actual_us","planned_us","applied_us","held","held_us","received_us"))<0
            or r["release_us"]-r["received_us"]!=r["actual_us"]
            or r["held_us"]>r["actual_us"] or not r["held"] and r["held_us"]
            or eligible and r["mode"]=="immediate" and r["held"]):
        raise ValueError(f"inconsistent pace event {r['game_frame']}")
    return r


def transform(s):
    def once(key, replacement):
        nonlocal s
        if s.count(key)!=1:
            raise ValueError(f"P6.6 window probe expected one occurrence of {key!r}")
        s = s.replace(key,replacement)

    once("    held: Option<(Arc<Frame>, Instant, Instant)>,",
         "    held: Option<(Arc<Frame>, Instant, Instant, Option<P66Turn>)>,")
    once("let (frame, start, received) = match self.pace.held.take()",
         "let (frame, start, received, mut p66_turn) = match self.pace.held.take()")
    once("""                        let start = self.pace.start_time(&frame, received);
                        (Arc::new(frame), start, received)""",
         """                        // Always update the real lead history, even in the A/B variant.
                        let planned = self.pace.start_time(&frame, received);
                        let (start, turn) = P66Turn::begin(&self.pace, &frame, received, planned, self.in_vr);
                        (Arc::new(frame), start, received, turn)""")
    once("                pace.held = Some((frame, start, received));",
         """                if let Some(turn) = p66_turn.as_mut() {
                    turn.held += 1;
                    turn.first_hold.get_or_insert_with(Instant::now);
                }
                pace.held = Some((frame, start, received, p66_turn));""")
    once("self.pace.held.as_ref().map(|(_, start, _)|",
         "self.pace.held.as_ref().map(|(_, start, _, _)|")
    anchor = "            // The frame before is drawn as the game made it before the next, shown or not: the"
    once(anchor,"""            if let Some(turn) = p66_turn {
                turn.release(&frame, received, start, pace.split, modal, minimised);
            }
"""+anchor)
    return s + "\n" + (HERE/"pace_probe.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    path = (tree/"crates/render/src/window/mod.rs").resolve()
    root = HERE.parents[1]
    if not path.is_relative_to(tree.resolve()) or any(path.is_relative_to(root/p) for p in
            ("stock","upstream","build/p0","build/p2","build/p3","build/p4","build/p4-scan",
             "build/p41","build/p4next","build/p5","build/p62","build/p63","build/p64")):
        raise ValueError("P6.6 pace probe requires an isolated disposable archive")
    output = transform(path.read_text(encoding="utf-8"))
    path.write_text(output,encoding="utf-8",newline="\n")
