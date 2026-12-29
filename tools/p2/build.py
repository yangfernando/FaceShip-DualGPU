"""Reproduce the P2 test build without touching the P0 checkouts or binaries."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build/p2"
TREE = BUILD / "src"
TARGET = BUILD / "target"
EXE = TARGET / "release/sb4-game.exe"
STOCK = ROOT / "stock"
COMMIT = "3aef36597dd2618f7b76915c980397f8a84993f1"
ARCHIVE = BUILD / "sources.zip"


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def generate():
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=STOCK, text=True).strip() != COMMIT:
        raise ValueError("stock revision mismatch")
    if not (STOCK / "game/code/table/Cargo.toml").is_file():
        raise ValueError("P0 stock generated code missing")
    BUILD.mkdir(parents=True, exist_ok=True)
    if not ARCHIVE.exists():
        subprocess.run(["git", "archive", "--format=zip", "-o", str(ARCHIVE), COMMIT], cwd=STOCK, check=True)
    with zipfile.ZipFile(ARCHIVE) as z:
        if z.comment != COMMIT.encode("ascii"):
            raise ValueError("wrong archive revision")
        if not TREE.exists():
            TREE.mkdir()
            z.extractall(TREE)
            shutil.copytree(STOCK / "game/code", TREE / "game/code")


def apply_modules(stable):
    import split
    import mirror
    import readback
    # Construct changes from the pinned source every time. Copy only changed files.
    import tempfile
    with tempfile.TemporaryDirectory(dir=BUILD) as folder, zipfile.ZipFile(ARCHIVE) as z:
        tmp = Path(folder)
        z.extractall(tmp)
        split.patch(tmp, stable_emitters=True) if stable else split.patch(tmp)
        mirror.patch(tmp)
        readback.patch(tmp)
        originals = set(z.namelist())
        changes = {}
        for file in tmp.rglob("*"):
            if not file.is_file():
                continue
            rel = file.relative_to(tmp).as_posix()
            data = file.read_bytes()
            if rel not in originals or data != z.read(rel):
                changes[rel] = data
        record = BUILD / "generated.json"
        previous = json.loads(record.read_text()) if record.exists() else {}
        for rel in set(previous) | set(changes):
            dest = TREE / rel
            if not dest.resolve().is_relative_to(TREE.resolve()):
                raise ValueError(rel)
            if dest.exists() and digest(dest) != previous.get(rel) and (
                    rel not in originals or dest.read_bytes() != z.read(rel)):
                raise ValueError(f"untracked local change: {dest}")
        for rel in set(previous) | set(changes):
            dest = TREE / rel
            data = changes[rel] if rel in changes else z.read(rel)
            if not dest.exists() or dest.read_bytes() != data:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        result = {rel: digest(TREE / rel) for rel in sorted(changes)}
        record.write_text(json.dumps(result, indent=2))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--jobs", type=int, default=10, choices=range(1, 17))
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--stable", action="store_true")
    args = parser.parse_args()
    generate()
    env = dict(os.environ, CARGO_HOME=str(ROOT / "build/p0/cargo"),
               CARGO_TARGET_DIR=str(TARGET), TEMP=str(ROOT / "build/p0/tmp"),
               TMP=str(ROOT / "build/p0/tmp"), CARGO_BUILD_JOBS=str(args.jobs))

    def cargo(action, *extra, game=False):
        subprocess.run(["cargo", action, "--offline", "--locked", *extra],
                       env=env, cwd=TREE / "game" if game else TREE, check=True)

    if args.warm:
        cargo("build", "--release", "-p", "sb4-code", game=True)
        cargo("build", "-p", "sb4-shaders")
        return
    changed = apply_modules(args.stable)
    cargo("run", "-p", "sb4-shaders")
    if args.test:
        cargo("test", "-p", "sb4-shaders", "-p", "sb4-render")
    cargo("build", "--release", game=True)
    manifest = dict(commit=COMMIT, sources=changed, stable_emitters=args.stable,
                    tools={p.name: digest(p) for p in sorted(HERE.iterdir()) if p.is_file()},
                    pathtrace=digest(TREE / "crates/render/shaders/pathtrace.spv"), exe=digest(EXE))
    (BUILD / "manifest.json").write_text(json.dumps(manifest, indent=2))
    print(EXE, manifest["exe"])


if __name__ == "__main__":
    main()
