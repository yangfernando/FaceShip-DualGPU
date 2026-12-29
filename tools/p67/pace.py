"""Install and independently verify native dual-GPU pacing on a P6.4 copy.

SB4_P67_PACE=native (default) or legacy. SB4_P67_LOG=1 gives one detailed
record per released game frame. Otherwise reports are sampled and cumulative.
"""
from pathlib import Path

HERE = Path(__file__).resolve().parent
REQUIRED = ("native","behind","interpolating","show","due")
BLOCKED = ("fast","fixed","frozen","paused","split","modal","minimized","vr","limited")


def transform(source):
    def once(key, replacement):
        nonlocal source
        if source.count(key)!=1:
            raise ValueError(f"P6.7 requires a unique window anchor {key!r}")
        source = source.replace(key,replacement)

    once("    held: Option<(Arc<Frame>, Instant, Instant)>,", """    held: Option<(Arc<Frame>, Instant, Instant, P67Turn)>,
    p67: P67Stats,""")
    once("            held: None,", "            held: None,\n            p67: P67Stats::default(),")
    once("""            let (frame, start, received) = match self.pace.held.take() {
                Some(held) => held,""", """            let (frame, planned, received, pending) = match self.pace.held.take() {
                Some((frame, start, received, turn)) => (frame, start, received, Some(turn)),""")
    once("""                        let start = self.pace.start_time(&frame, received);
                        (Arc::new(frame), start, received)""",
         """                        // Keep the upstream history even for pictures released immediately.
                        let start = self.pace.start_time(&frame, received);
                        (Arc::new(frame), start, received, None)""")
    anchor = "            let minimised = self.platform.is_minimised();"
    once(anchor,anchor+"""
            let mut turn = pending.unwrap_or_else(|| self.p67_turn(&frame, received, planned, modal, minimised));
            let start = turn.gate.start(p67_config().native, received, turn.planned);""")
    once("                pace.held = Some((frame, start, received));",
         """                turn.held += 1;
                turn.first_hold.get_or_insert_with(Instant::now);
                pace.held = Some((frame, start, received, turn));""")
    once("self.pace.held.as_ref().map(|(_, start, _)|",
         "self.pace.held.as_ref().map(|(_, start, _, _)|")
    anchor = "            // The frame before is drawn as the game made it before the next, shown or not: the"
    once(anchor,"            self.pace.p67.release(turn, frame.number, received, start);\n"+anchor)
    return source + "\n" + (HERE/"pace.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    path = (tree/"crates/render/src/window/mod.rs").resolve()
    root = HERE.parents[1]
    if not path.is_relative_to(tree.resolve()) or any(path.is_relative_to(root/p) for p in
            ("stock","upstream","build/p0","build/p2","build/p3","build/p4","build/p4-scan",
             "build/p41","build/p4next","build/p5","build/p62","build/p63","build/p64","build/p66")):
        raise ValueError("P6.7 needs an isolated source tree")
    output = transform(path.read_text(encoding="utf-8"))
    path.write_text(output,encoding="utf-8",newline="\n")


def parse(line: str) -> dict:
    if not line.startswith("[p67-pace] "):
        return {}
    r = dict(tag="p67-pace")
    for token in line.split()[1:]:
        name, sep, value = token.partition("=")
        if not sep or name in r or not value:
            raise ValueError(f"invalid pacing field {token}")
        r[name] = value if name=="mode" else int(value)
    try:
        if (r["mode"] not in ("native","legacy")
                or any(r[k] not in (0,1) for k in REQUIRED+BLOCKED+("eligible","applied"))
                or min(v for v in r.values() if isinstance(v,int))<0):
            raise ValueError("invalid pace mode, flags or time")
        allowed = r["fitting"]==1 and all(r[k] for k in REQUIRED) and not any(r[k] for k in BLOCKED)
        applied = allowed and r["mode"]=="native"
        if (r["eligible"]!=allowed or r["applied"]!=applied
                or r["applied_us"]!=(0 if applied else r["planned_us"])
                or r["planned_us"]>50000 or r["release_us"]-r["received_us"]!=r["actual_us"]
                or r["held_us"]>r["actual_us"] or not r["held"] and r["held_us"]
                or applied and r["held"] or not r["seq"]
                or not r["applied_total"]<=r["eligible_total"]<=r["seq"]
                or r["saved_total_us"]>50000*r["applied_total"]):
            raise ValueError(f"inconsistent pacing record {r['game_frame']}")
    except KeyError as exc:
        raise ValueError(f"missing pacing field {exc}") from exc
    return r


def verify(lines, mode="native", detailed=True):
    """Stream a game log. Detailed counters must replay exactly from the events."""
    if isinstance(lines,str):
        lines = lines.splitlines()
    previous = None
    events = held = transitions = actual = adjusted = 0
    for line in lines:
        r = parse(line)
        if not r:
            continue
        if r["mode"]!=mode:
            raise ValueError("pacing mode changed")
        if previous is not None:
            if previous["release_us"]>r["received_us"]+1 or r["game_frame"]<=previous["game_frame"]:
                raise ValueError("out of order scheduling")
            transitions += previous["behind"]!=r["behind"]
        distance = r["seq"]-(previous["seq"] if previous else 0)
        if not 1<=distance<=120 or (detailed or previous is None) and distance!=1:
            raise ValueError("missing or duplicate pacing event")
        for field,amount,multiplier in (
                ("eligible_total",r["eligible"],1), ("applied_total",r["applied"],1),
                ("saved_total_us",r["planned_us"]-r["applied_us"],50000)):
            delta = r[field]-(previous[field] if previous else 0)
            if not amount<=delta<=amount+(distance-1)*multiplier:
                raise ValueError(f"invalid {field} at {r['game_frame']}")
        if mode=="legacy" and r["applied_total"] or mode=="native" and r["applied_total"]!=r["eligible_total"]:
            raise ValueError("inconsistent cumulative pacing decisions")
        previous = r
        events += 1
        held += int(r["held"]>0)
        if r["applied"]:
            actual += r["actual_us"]
            adjusted += int(r["planned_us"]>0)
    if previous is None:
        raise ValueError("no P6.7 pacing events")
    return dict(mode=mode,detailed=detailed,records=events,last_seq=previous["seq"],
                last_game_frame=previous["game_frame"],eligible=previous["eligible_total"],
                applied=previous["applied_total"],planned_wait_removed_us=previous["saved_total_us"],
                observed_held=held,observed_transitions=transitions,observed_adjusted=adjusted,
                observed_immediate_total_us=actual)
