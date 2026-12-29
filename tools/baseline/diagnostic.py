"""Reproduce the per-draw trace timing audit in a private, ignored build tree."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[2]
STOCK = ROOT / "stock"
BUILD = ROOT / "build" / "p0"
TREE = BUILD / "diagnostic"
TARGET = BUILD / "diagnostic-target"
COMMIT = "3aef36597dd2618f7b76915c980397f8a84993f1"


def prepare():
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=STOCK, text=True).strip() != COMMIT:
        raise ValueError("Unexpected stock revision")
    if not (STOCK / "game/code/table/Cargo.toml").is_file():
        raise ValueError("Generate stock/game/code first")
    TREE.mkdir(exist_ok=False)
    archive = TREE / "sources.zip"
    subprocess.run(["git", "archive", "--format=zip", "-o", str(archive), COMMIT],
                   cwd=STOCK, check=True)
    with zipfile.ZipFile(archive) as z:
        z.extractall(TREE)
    shutil.copytree(STOCK / "game/code", TREE / "game/code")


def compile_game(jobs):
    env = dict(os.environ, CARGO_HOME=str(BUILD / "cargo"), CARGO_TARGET_DIR=str(TARGET),
               CARGO_BUILD_JOBS=str(jobs), TEMP=str(BUILD / "tmp"), TMP=str(BUILD / "tmp"))
    cmd = ["cargo", "build", "--release", "--offline", "--locked"]
    subprocess.run(cmd, cwd=TREE / "game", env=env, check=True)


TRACE = """
    pub fn audit_row(&mut self, f: usize, row: usize, game: u64, shown: bool) {
        if let Some(t) = self.timer.as_mut() {
            if let Some(meta) = t.fresh_audit[f].take() {
                t.pending_audit[f] = Some((row, game, shown, meta));
            }
        }
    }

    pub fn audit_write(&mut self, gpu: &Gpu, file: &std::path::Path) -> std::io::Result<()> {
        use std::io::Write;
        let Some(t) = self.timer.as_mut() else { return Ok(()) };
        // The renderer has already waited for idle. Recover the final slot results
        // without submitting any GPU commands or changing the stock timer.
        for f in 0..FRAMES_IN_FLIGHT {
            if t.written[f] && t.pending_audit[f].is_some() {
                let mut data = [0u64; TIMER_MARKS];
                if unsafe { gpu.device.get_query_pool_results(t.pool, (f*TIMER_MARKS) as u32, &mut data, vk::QueryResultFlags::TYPE_64) }.is_ok() {
                    if let Some(tag) = t.pending_audit[f].take() {
                        t.audit.push((tag, f, data));
                    }
                }
            }
        }
        t.audit.sort_unstable_by_key(|r| r.0.0);
        let mut out = std::io::BufWriter::new(std::fs::File::create(file.with_extension("trace.csv"))?);
        write!(out, "row,game_frame,shown,slot,trace_frame,width,rows,rate,paths,phase,bounces,period_ns,bits,tick0")?;
        for i in 1..TIMER_MARKS { write!(out, ",tick{i}")?; }
        for name in TIMER_NAMES { write!(out, ",{name}_us")?; }
        writeln!(out)?;
        let bits = gpu.timestamp_bits;
        let mask = if bits >= 64 {u64::MAX} else {(1u64 << bits) - 1};
        for &((row, game, shown, meta), slot, ticks) in &t.audit {
            write!(out, "{row},{game},{},{slot}", shown as u8)?;
            for value in meta { write!(out, ",{value}")?; }
            write!(out, ",{},{bits}", t.period)?;
            for value in ticks { write!(out, ",{value}")?; }
            for pair in ticks.windows(2) {
                write!(out, ",{:.6}", (pair[1].wrapping_sub(pair[0]) & mask) as f64 * t.period / 1e3)?;
            }
            writeln!(out)?;
        }
        out.flush()
    }
"""


def insert(file, replacements, check):
    dest = TREE / "crates/render/src" / file
    with zipfile.ZipFile(TREE / "sources.zip") as z:
        if z.comment != COMMIT.encode("ascii"):
            raise ValueError("Unexpected diagnostic source revision")
        source = z.read("crates/render/src/" + file)
        text = source.decode("utf-8")
    for before, after in replacements:
        if text.count(before) != 1:
            raise ValueError(f"{file}: expected unique anchor {before}")
        text = text.replace(before, before + after)
    current = dest.read_bytes()
    if current == text.encode("utf-8"):
        return
    if check or current != source:
        raise ValueError(f"{file}: unexpected working copy, refusing to replace")
    dest.write_text(text, encoding="utf-8", newline="\n")


def patch(check=False):
    insert("trace.rs", [
        ("struct Timer {", """
    fresh_audit: [Option<[u32; 7]>; FRAMES_IN_FLIGHT],
    pending_audit: [Option<(usize, u64, bool, [u32; 7])>; FRAMES_IN_FLIGHT],
    audit: Vec<((usize, u64, bool, [u32; 7]), usize, [u64; TIMER_MARKS])>,"""),
        ("Some(Timer {", """
            fresh_audit: [None; FRAMES_IN_FLIGHT],
            pending_audit: [None; FRAMES_IN_FLIGHT],
            audit: Vec::new(),"""),
        ("if unsafe { d.get_query_pool_results(self.pool, first, &mut data, vk::QueryResultFlags::TYPE_64) }.is_ok() {", """
                if let Some(tag) = self.pending_audit[f].take() {
                    self.audit.push((tag, f, data));
                }"""),
        ("t.begin(d, cmd, f);", """
                    t.pending_audit[f] = None;
                    t.fresh_audit[f] = Some([constants.frame, constants.width, constants.height,
                        constants.rate, constants.paths, constants.phase, constants.bounces]);"""),
        ("impl Tracer {", TRACE),
    ], check)
    insert("renderer.rs", [
        ("let row = log.drawn(entered, waited_before + fence_wait + drained, presented_in, frame.number, blocks.is_some(), target.is_some());", """
            if let Some(t) = self.tracer.as_mut() {
                t.audit_row(f, row, frame.number, target.is_some());
            }"""),
        ("sb4_perf::closing(\"the graphics card is idle\");", """
        if let (Some(t), Some(file)) = (self.tracer.as_mut(), self.settings.frame_log.as_deref()) {
            if let Err(e) = t.audit_write(&self.gpu, file) { eprintln!("[audit] failed to write trace log: {e}"); }
        }"""),
    ], check)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Verify patched sources without building")
    parser.add_argument("--jobs", type=int, default=8, choices=range(1, 13))
    args = parser.parse_args()
    if not TREE.exists() and not args.check:
        prepare()
    patch(args.check)
    if not args.check:
        compile_game(args.jobs)
    exe = TARGET / "release" / "sb4-game.exe"
    print(exe, hashlib.sha256(exe.read_bytes()).hexdigest())
