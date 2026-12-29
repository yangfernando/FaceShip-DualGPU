"""Share immutable scene classification and per-pair CPU memo tables only."""
from pathlib import Path

HERE = Path(__file__).resolve().parent


def once(text, key, value):
    if text.count(key) != 1:
        raise ValueError(f"unknown P6.1 scene anchor {key[:90]!r}")
    return text.replace(key,value)


def transform(text):
    text=once(text,"    p2_traces: u64,","    p2_traces: u64,\n    p61_pair: Option<P61ScenePair>,")
    text=once(text,"            p2_resources:0,p2_draws:0,p2_traces:0,",
              "            p2_resources:0,p2_draws:0,p2_traces:0,\n            p61_pair: None,")
    # Remembering wraps the parent's Remembering again. Capture the worker's
    # input identity before that wrapper, leaving its own cache intact.
    anchor="        let remembered = blended.map(Remembering::new);"
    text=once(text,anchor,"""        if self.gpu.p2_worker && let Some(pair) = self.p61_pair.as_mut() {
            pair.worker_input = p61_blend_id(blended);
        }
"""+anchor)
    anchor="""        self.p2_recorded = false;
        self.p2_draw(frame, blended, show)?;
        self.p2_draws += 1;"""
    text=once(text,anchor,"""        self.p2_recorded = false;
        self.p61_pair = if p61_scene() {
            Some(P61ScenePair {audit:p61_audit_scene(frame.number)?,..Default::default()})
        } else {None};
        let result = self.p2_draw(frame, blended, show);
        let pair = self.p61_pair.take();
        result?;
        if let Some(pair) = pair {
            pair.report(frame.number,self.p2_draws+1,frame.commands.len(),self.p2_recorded);
        }
        self.p2_draws += 1;""")
    anchor="""        worker.p2_draw(frame, blended, show)?;
        worker.p2_draws += 1;"""
    text=once(text,anchor,"""        worker.p61_pair = self.p61_pair.take();
        let result = worker.p2_draw(frame, blended, show);
        self.p61_pair = worker.p61_pair.take();
        result?;
        worker.p2_draws += 1;""")

    # Extract the original classifier in place. Its only device-local input
    # is the set of logical copy IDs, checked at both classification sites.
    start=text.index("    fn find_scene(")
    split=text.index("        let consts = &frame.consts[..];",start)
    selected=text.index("        let Some(&(main, _)) = cameras.iter().max_by_key",split)
    draw=text.index("        let mut parts: [Vec<trace::Record>; trace::PARTS]",selected)
    end=text.index("    /// What `draw`'s texture units show",draw)
    prefix=text[start:split]
    classify=text[split:selected]
    fill=text[draw:end]
    # These three values are device-local and change during binding.
    for line in ("        let mut lost = [0u32; 2];\n",
                 "        // (And draws whose brightest light is a glow from below the camera: see `told_lights`.)\n",
                 "        let mut glows = 0u32;\n",
                 "        let player_air = player.as_ref().map_or(0, |(air, _)| *air);\n"):
        classify=once(classify,line,"")
    if classify.count("self.")!=1 or "self.copies.contains(&t.id)" not in classify:
        raise ValueError("unexpected device-local dependency in P6.1 classifier")
    wrapper="""        let worker = self.gpu.p2_worker;
        let key = self.p61_pair.as_ref().map(|pair| P61SceneKey {
            draw:self.p2_draws+1,game:frame.number,frame:frame as *const Frame as usize,
            blend:if worker {pair.worker_input} else {p61_blend_id(blended)},
            blocks:blocks.map(|b|(b.as_ptr() as usize,b.len())),before:before.map(|b|b.len()),
            resources:self.p2_resources,cut:self.trace_cut,repeat:p4_index(),
        });
        let mut prepared = None;
        let mut save = None;
        if let (Some(pair),Some(key)) = (self.p61_pair.as_mut(),key) {
            let seen = if worker { &mut pair.worker } else { &mut pair.primary };
            if std::mem::replace(seen,true) { return Err("P6.1 repeated scene within one pair".into()); }
            if worker {
                save = Some((key,self.copies.clone()));
            } else {
                prepared = pair.consume(key,&self.copies);
            }
            pair.builds += u32::from(prepared.is_none());
        }
        let mut cpu = prepared.unwrap_or_else(||self.p61_classify(frame,blocks,blended));
        if self.p61_pair.as_ref().is_some_and(|p| p.reused && p.audit) {
            let reference = self.p61_classify(frame,blocks,blended);
            if !cpu.matches_reference(reference,&frame.consts[..],blended) {
                return Err("P6.1 independent scene audit mismatch".into());
            }
            if let Some(pair) = self.p61_pair.as_mut() {
                pair.checked = true;
                pair.builds += 1;
            }
        }
        let result = self.p61_bind_scene(f,frame,blocks,blended,before,&mut cpu);
        if let (Some(pair),Some((key,copies))) = (self.p61_pair.as_mut(),save) {
            pair.candidates = cpu.sizes.iter().sum();
            pair.saved = Some(Box::new(P61Saved { key,copies,analysis:cpu }));
        }
        result
    }

    fn p61_classify(&self, frame:&Frame, blocks:Option<&[Blocks]>, blended:Option<&dyn Blend>) -> P61Analysis {
"""
    classify_end="""        let main = cameras.iter().max_by_key(|c| c.1).map(|c| c.0);
        let mut sizes = [0usize; trace::PARTS];
        if let Some(camera) = main {
            for &(_,part,..) in found.iter().filter(|x| x.2 == camera) {
                if let Some(size) = sizes.get_mut(part) { *size += 1; }
            }
        }
        P61Analysis { found, main, sizes, camera_count:cameras.len(), left, shapes,
            mirrors, left_blends, left_copies, reflect_only, unplaced, shadows, player,
            ..Default::default() }
    }

    #[allow(clippy::too_many_arguments)]
"""
    signature=prefix.replace("fn find_scene(","fn p61_bind_scene(")
    signature=once(signature,"        before: Option<&[Blocks]>,",
                   "        before: Option<&[Blocks]>,\n        cpu: &mut P61Analysis,")
    setup="""        let Some(main) = cpu.main else { return Ok(None) };
        let consts = &frame.consts[..];
        let found = &cpu.found;
        let sizes = cpu.sizes;
        let (left,shapes,unplaced) = (cpu.left,cpu.shapes,cpu.unplaced);
        let (mirrors,reflect_only,shadows,player) = (&cpu.mirrors,&cpu.reflect_only,&cpu.shadows,&cpu.player);
        let left_copies = &cpu.left_copies;
        let player_air = player.as_ref().map_or(0, |(air, _)| *air);
        let mut lost = [0u32; 2];
        let mut glows = 0u32;
        let [across, down] = self.efb_scale;
        let aspect = self.settings.aspect as f32;
        let native_x = across * aspect.min(16.0 / 9.0) / aspect;
"""
    for field,typ in (("told_by","(u32, u32), u32"),("placing_by","(u32, u32, u32), u64"),
                      ("far_by","(u32, u32), u64")):
        fill=once(fill,f"let mut {field}: FastMap<{typ}> = FastMap::default();",f"let {field} = &mut cpu.{field};")
    fill=once(fill,"shadows.iter().chain(&mirrors)","shadows.iter().chain(mirrors)")
    fill=once(fill,"if let Some((air, group)) = &player","if let Some((air, group)) = player")
    fill=once(fill,"                cameras.len(),","                cpu.camera_count,")
    fill=once(fill,"            left_blends.sort_by_key(","            let mut left_blends = cpu.left_blends.clone();\n            left_blends.sort_by_key(")
    text=text[:split]+wrapper+classify+classify_end+signature+setup+fill+text[end:]
    return text+"\n"+(HERE/"scene.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    file=tree/"crates/render/src/renderer.rs"
    if not file.resolve().is_relative_to(HERE.parents[1]/"build/p61"):
        raise ValueError("P6.1 requires a private source archive")
    file.write_text(transform(file.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")
