"""Install optional host timing in a disposable P6.6 renderer tree."""
from pathlib import Path
import math

HERE = Path(__file__).resolve().parent
CSV = {f"{name}_{bound}_us" for name in ("wait","graphics","dma") for bound in ("begin","end")}
TAGS = {"p66-cpu", "p66-queue", "p66-place", "p66-clock"}


def parse(line: str) -> dict:
    """Return one typed event or {}. Times are sb4_perf::now_us() except
    waited_before_us and drained_us, which are durations. Zero pairs mean
    that this stage was skipped. Queue CSV values are in submission order.
    """
    tag = line.partition(" ")[0][1:-1]
    if tag not in TAGS:
        return {}
    row = dict(tag=tag)
    for token in line.split()[1:]:
        name, sep, value = token.partition("=")
        if not sep or name in row or not value:
            raise ValueError(f"invalid {tag} field {token}")
        if name == "pci":
            row[name] = value
        elif tag=="p66-queue" and name in CSV:
            row[name] = [int(x) for x in value.split(",")]
        elif name == "period_ns":
            row[name] = float(value)
            if not math.isfinite(row[name]) or row[name]<=0:
                raise ValueError("invalid calibration period")
        else:
            row[name] = int(value)
    if row["worker"] not in (0,1) or not row["pci"]:
        raise ValueError("missing device identity")
    if tag=="p66-queue":
        if not 1<=row["packets"]<=5 or any(len(row[k])!=row["packets"] for k in CSV):
            raise ValueError("incomplete packet times")
    return row


def template(name):
    return (HERE / f"cpu_{name}.rs").read_text(encoding="utf-8").rstrip()


def once(src, before, after):
    if src.count(before)!=1:
        raise ValueError(f"P6.6 CPU expected one {before!r}")
    return src.replace(before,after)


def renderer(src):
    src = once(src,"    p2_traces: u64,", """    p2_traces: u64,
    p66_draws: u64,
    p66_traces: u64,
    p66_calibration_due: u64,""")
    src = once(src,"p2_resources:0,p2_draws:0,p2_traces:0,", """p2_resources:0,p2_draws:0,p2_traces:0,
            p66_draws:0,p66_traces:0,p66_calibration_due:0,""")
    start = src.index("    pub fn wait_for_place(&mut self) {")
    end = src.index("\n    }",start)
    place = src[start:end]
    place = once(place,"        let waiting = Instant::now();", """        let p66 = crate::renderer::p66_enabled();
        let p66_begin = if p66 {sb4_perf::now_us()} else {0};
        let waiting = Instant::now();""")
    place = once(place,"        let _ = self.wait_for_slot(self.current);", """        let _ = self.wait_for_slot(self.current);
        let p66_fence = if p66 {sb4_perf::now_us()} else {0};""")
    place += """
        if p66 {
            let end = sb4_perf::now_us();
            eprintln!("[p66-place] worker={} pci={} next_draw={} slot={} begin_us={p66_begin} fence_us={p66_fence} end_us={end}",
                self.gpu.p2_worker as u8, self.gpu.p2_pci, self.p66_draws+1, self.current);
        }"""
    src = src[:start]+place+src[end:]
    start = src.index("    fn render_pass_now(")
    end = src.index("\n        Ok(())\n    }",start)
    draw = src[start:end]
    draw = once(draw,"        self.units_cache.clear();\n        let remembered = blended.map(Remembering::new);", """        let p66 = matches!(pass, Pass::Game) && crate::renderer::p66_enabled();
        let p66_tick = || if p66 { sb4_perf::now_us() } else { 0u64 };
        let p66_entered = p66_tick();
        let (mut p66_textures_begin, mut p66_textures_end, mut p66_geometry_end, mut p66_resources_end) = (0,0,0,0);
        let (mut p66_worker_begin, mut p66_worker_end) = (0,0);
        let (mut p66_acquire_begin, mut p66_acquire_end) = (0,0);
        let (mut p66_present_begin, mut p66_present_end) = (0,0);
        let (mut p66_copy_begin, mut p66_copy_end) = (0,0);
        let mut p66_shown = false;
        self.units_cache.clear();
        let remembered = blended.map(Remembering::new);""")

    def stamp(anchor, before=None, after=None, declare=False):
        nonlocal draw
        line = next(line for line in draw.splitlines() if anchor in line)
        pad = line[:len(line)-len(line.lstrip())]
        def at(name):
            return pad+("let " if declare else "")+"p66_"+name+" = p66_tick();"
        insert = ([at(before)] if before else [])+[line]+([at(after)] if after else [])
        draw = once(draw,line,"\n".join(insert))

    stamp("self.wait_for_slot(f).map_err", "fence_begin", "fence_end", True)
    stamp('mark("let go", None);', after="cleanup", declare=True)
    stamp("let textures = self.upload_textures(", "textures_begin", "textures_end")
    stamp("self.upload_geometry(frame, f, textures)?;", after="geometry_end")
    stamp('mark("geometry", None);', after="resources_end")
    stamp("let acquired = self.gpu.acquire(", "acquire_begin", "acquire_end")
    stamp("self.p3_worker_first(frame, blended, show)?;", "worker_begin", "worker_end")
    stamp("let traced = if game {", before="trace_begin", declare=True)
    stamp('mark("traced", None);', before="trace_end", declare=True)
    stamp('mark("recorded", None);', after="recorded", declare=True)
    stamp('map_err(vk_err("submit frame"))?;', "submit_begin", "submit_end", True)
    stamp("let queued = self.gpu.present(", "present_begin", "present_end")
    stamp('mark("presented", None);', after="presented", declare=True)
    stamp('map_err(vk_err("wait for copies"))?;', "copy_begin", "copy_end")
    anchor = "            // (The image is counted as presented by now: the marker is for the frame before"
    draw = once(draw,anchor, "            p66_shown = handed_over;\n"+anchor)
    anchor = "        if !self.gpu.p2_worker && !read_back.is_empty() {"
    draw = once(draw,anchor,"        let p66_reads = read_back.len();\n"+anchor)
    return src[:start]+draw+"\n"+template("finish")+src[end:]+"\n"+template("clock")+"\n"


def bridge(src):
    def replace(before, after):
        nonlocal src
        src = once(src,before,after)

    def follow(line, extra):
        replace(line,line+"\n"+extra)

    follow("struct End {","    p66: P66Queue,")
    follow("        let mut ep = Self {","            p66: P66Queue::default(),")
    # Capture the actual Vulkan submissions. Command buffer closure and
    # semaphore/fence setup are deliberately outside each pair of ticks.
    replace("""            self.d
                .queue_submit2(self.queue, &info, signal)
                .map_err(err("submit commands"))?;""", """            let begin = self.p66.tick();
            self.d
                .queue_submit2(self.queue, &info, signal)
                .map_err(err("submit commands"))?;
            self.p66.last = [begin, self.p66.tick()];""")
    line = '        unsafe { self.d.queue_submit2(queue, &[info], fence) }.map_err(err("P4.1 submit"))?;'
    replace(line,"        let begin = self.p66.tick();\n"+line+"\n        self.p66.last = [begin, self.p66.tick()];")
    follow("    if prefix || (!early && i == 0) {","        state.worker.p66.start();")
    replace("        pending.consume += state.primary.wait(index)?;", """        let begin = state.worker.p66.tick();
        pending.consume += state.primary.wait(index)?;
        state.worker.p66.waits[p63_order(early,i)] = [begin, state.worker.p66.tick()];""")
    follow("        worker.p41_submit(worker.queue,Some(cmd),None,None,Some(worker.dma.gate(f,i)))?;",
           "        worker.p66.graphics[p63_order(early,i)] = worker.p66.last;")
    follow("            Some(worker.dma.gate(f,i)),last.then(||worker.dma.join(f)))?;",
           "        worker.p66.dma[p63_order(early,i)] = worker.p66.last;")
    replace("        if last { worker.p41_join(f)?; }","""        if last {
            worker.p41_join(f)?;
            worker.p66.join = worker.p66.last;
        }""")
    follow("        worker.submit(cmd,Some(index))?;", "        worker.p66.graphics[p63_order(early,i)] = worker.p66.last;")
    follow("    if !prefix { pending.exported += 1; }","""    if i+1 == bands.len() {
        worker.p66.finish(gpu, key, f, early, bands.len());
    }""")
    follow("    let master = p41_end(&mut bridge, gpu)?;","    master.p66.start();")
    replace("    master.begin(f, COUNT)", "    master.p66.prefix = master.p66.last;\n    master.begin(f, COUNT)")
    follow("    master.submit(cmd, None)?;", "    master.p66.bounce = master.p66.last;")
    replace("        ready+=state.worker.wait(index)?;", """        let begin = master.p66.tick();
        ready+=state.worker.wait(index)?;
        master.p66.waits[p63_order(early,i)] = [begin, master.p66.tick()];""")
    follow("        bytes += packet_bytes;", "        master.p66.dma[p63_order(early,i)] = master.p66.last;")
    replace("    if active { master.p41_join(f)?; }", """    if active {
        master.p41_join(f)?;
        master.p66.join = master.p66.last;
    }""")
    follow("    let consume = pending.consume;", "    master.p66.finish(gpu, key, f, early, bands.len());")
    return src+"\n"+template("queue")+"\n"


def patch(tree: Path):
    path = tree.resolve()/"crates/render/src"
    if not path.resolve().is_relative_to((HERE.parents[1]/"build/p66").resolve()):
        raise ValueError("P6.6 timings require an isolated build/p66 copy")
    changes = {}
    for name, transform in (("renderer.rs",renderer),("p3_bridge.rs",bridge)):
        file = path / name
        if not file.resolve().is_relative_to(path.resolve()):
            raise ValueError("unexpected render source")
        changes[file] = transform(file.read_text(encoding="utf-8"))
    for file, text in changes.items():
        file.write_text(text,encoding="utf-8",newline="\n")
