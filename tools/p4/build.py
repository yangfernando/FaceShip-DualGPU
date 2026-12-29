"""Reproduce the fixed-work renderer in an isolated tree layered on P3."""
from pathlib import Path
import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import zipfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
BUILD = ROOT / "build/p4"
TREE = BUILD / "src"
TARGET = BUILD / "target"
EXE = TARGET / "release/sb4-game.exe"
P2, P3 = HERE.parent/"p2", HERE.parent/"p3"
sys.path.extend([str(P3),str(P2)])
spec = importlib.util.spec_from_file_location("p4base", P2 / "build.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
COMMIT = base.COMMIT
digest = base.digest
base.BUILD, base.TREE, base.ARCHIVE = BUILD, TREE, BUILD/"sources.zip"


def sources(extra=()):
    import split, mirror, readback
    import bridge, renderer, dispatch
    import fixed, telemetry
    with tempfile.TemporaryDirectory(dir=BUILD) as folder, zipfile.ZipFile(base.ARCHIVE) as z:
        tree = Path(folder)
        z.extractall(tree)
        split.patch(tree, stable_emitters=True)
        for module in (mirror, readback, bridge, renderer, dispatch, fixed, telemetry, *extra):
            module.patch(tree)
        original = set(z.namelist())
        changes = {}
        for path in tree.rglob("*"):
            if path.is_file():
                rel = path.relative_to(tree).as_posix()
                data = path.read_bytes()
                if rel not in original or z.read(rel) != data:
                    changes[rel] = data
        record = BUILD/"generated.json"
        previous = json.loads(record.read_text()) if record.exists() else {}
        for rel in set(previous) | set(changes):
            dest = TREE / rel
            if not dest.resolve().is_relative_to(TREE.resolve()):
                raise ValueError(rel)
            if dest.exists() and digest(dest) != previous.get(rel) and (
                    rel not in original or dest.read_bytes() != z.read(rel)):
                raise ValueError(f"untracked local change: {dest}")
        for rel in set(previous) | set(changes):
            dest = TREE / rel
            data = changes[rel] if rel in changes else z.read(rel)
            if not dest.exists() or dest.read_bytes() != data:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        generated = {rel:digest(TREE/rel) for rel in sorted(changes)}
        record.write_text(json.dumps(generated, indent=2))
        return generated


def main():
    global BUILD, TREE, TARGET, EXE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--scan", action="store_true", help="build the partition sweep separately")
    parser.add_argument("--jobs", type=int, default=10, choices=range(1,17))
    args = parser.parse_args()
    extra = ()
    if args.scan:
        BUILD = ROOT/"build/p4-scan"
        TREE, TARGET = BUILD/"src", BUILD/"target"
        EXE = TARGET/"release/sb4-game.exe"
        base.BUILD, base.TREE, base.ARCHIVE = BUILD, TREE, BUILD/"sources.zip"
        if not args.warm:
            import sweep
            extra = (sweep,)
    base.generate()
    env = dict(os.environ, CARGO_HOME=str(ROOT/"build/p0/cargo"), CARGO_TARGET_DIR=str(TARGET),
               TEMP=str(ROOT/"build/p0/tmp"), TMP=str(ROOT/"build/p0/tmp"), CARGO_BUILD_JOBS=str(args.jobs))

    def cargo(action, *extra, game=False):
        subprocess.run(["cargo", action, "--offline", "--locked", *extra],
                       env=env, cwd=TREE/"game" if game else TREE, check=True)

    if args.warm:
        cargo("build", "--release", game=True)
        cargo("build", "-p", "sb4-shaders")
        return
    changed = sources(extra)
    cargo("run", "-p", "sb4-shaders")
    if args.test:
        cargo("test", "-p", "sb4-render", "-p", "sb4-shaders")
    cargo("build", "--release", game=True)
    manifest = dict(commit=COMMIT, sources=changed, stable_emitters=True,
                    tools={p.relative_to(ROOT).as_posix():digest(p) for d in (P2,P3,HERE)
                           for p in sorted(d.iterdir()) if p.is_file()},
                    pathtrace=digest(TREE/"crates/render/shaders/pathtrace.spv"),exe=digest(EXE))
    (BUILD/"manifest.json").write_text(json.dumps(manifest,indent=2))
    print(EXE, manifest["exe"])


if __name__=="__main__":
    main()
