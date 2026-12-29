"""Layer duplicate work pruning on verified P6.10 generated sources in a private source and target tree."""
from pathlib import Path
import argparse
import importlib.util
import json
import os
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
P67 = HERE.parent / "p67"
P68 = HERE.parent/"p68"
P610 = HERE.parent/"p610"
BUILD = ROOT / "build/p61"
TREE = BUILD / "src"
TARGET = BUILD / "target"
EXE = TARGET / "release/sb4-game.exe"
P2, P3, P4 = (HERE.parent / name for name in ("p2", "p3", "p4"))
P41 = HERE.parent/"p41"
NEXT = HERE.parent/"p4next"
P5 = HERE.parent/"p5"
P62 = HERE.parent/"p62"
P63 = HERE.parent/"p63"
P64 = HERE.parent/"p64"
P66 = HERE.parent/"p66"
sys.path.extend([str(P610),str(P68),str(P67),str(P66),str(P64),str(P63),str(P62),str(P5),str(NEXT),str(P41),str(P4)])
spec = importlib.util.spec_from_file_location("p41base", P4 / "build.py")
base = importlib.util.module_from_spec(spec)
spec.loader.exec_module(base)
COMMIT = base.COMMIT
digest = base.digest
base.BUILD, base.TREE, base.TARGET, base.EXE = BUILD, TREE, TARGET, EXE
base.base.BUILD, base.base.TREE, base.base.ARCHIVE = BUILD, TREE, BUILD/"sources.zip"


PREVIOUS = ROOT / "build/p610"
PARENT_SHA = "674ea66210a5d7c01425d3ccc77a2bcaa425014af18f9583b55ced0d6d57367d"


def patch(tree):
    # Overlay the verified P6.10 source diff on the same stock archive.
    # No edits or copied build caches in the parent tree.
    manifest=json.loads((PREVIOUS/"manifest.json").read_text())
    if manifest["commit"]!=COMMIT or manifest["exe"]!=PARENT_SHA:
        raise ValueError("expected P6.10 final (02) manifest")
    for rel,sha in manifest["sources"].items():
        source=PREVIOUS/"src"/rel
        dest=tree/rel
        if not dest.resolve().is_relative_to(tree.resolve()) or digest(source)!=sha:
            raise ValueError(f"unverified P6.10 source: {rel}")
        dest.parent.mkdir(parents=True,exist_ok=True)
        dest.write_bytes(source.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--warm", action="store_true")
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--test-only", action="store_true", help="run tests without replacing the live release")
    parser.add_argument("--jobs", type=int, default=10, choices=range(1,17))
    args = parser.parse_args()
    base.base.generate()
    env = dict(os.environ, CARGO_HOME=str(ROOT/"build/p0/cargo"), CARGO_TARGET_DIR=str(TARGET),
               TEMP=str(ROOT/"build/p0/tmp"), TMP=str(ROOT/"build/p0/tmp"), CARGO_BUILD_JOBS=str(args.jobs))

    def cargo(action, *extra, game=False):
        subprocess.run(["cargo", action, "--offline", "--locked", *extra],
                       env=env, cwd=TREE/"game" if game else TREE, check=True)

    if args.warm:
        cargo("build", "--release", game=True)
        cargo("build", "-p", "sb4-shaders")
        cargo("test","--no-run","-p","sb4-look","-p","sb4-render","-p","sb4-shaders")
        return
    import mode, scene, raster, resize
    changed = base.sources((sys.modules[__name__], mode, scene, raster, resize))
    cargo("run", "-p", "sb4-shaders")
    if args.test or args.test_only:
        cargo("test", "-p", "sb4-look", "p5_profile_tests")
        cargo("test", "-p", "sb4-render", "-p", "sb4-shaders")
        if args.test_only:
            return
    cargo("build", "--release", game=True)
    manifest = dict(parent=PARENT_SHA,commit=COMMIT, sources=changed, stable_emitters=True,
                    tools={p.relative_to(ROOT).as_posix():digest(p) for d in (P2,P3,P4,P41,NEXT,P5,P62,P63,P64,P66,P67,P68,P610,HERE)
                           for p in sorted(d.iterdir()) if p.is_file()},
                    pathtrace=digest(TREE/"crates/render/shaders/pathtrace.spv"),exe=digest(EXE))
    previous = json.loads((ROOT/"build/p64/manifest.json").read_text())
    manifest["opaque_bounce"]=digest(TREE/"crates/render/shaders/opaque_bounce.spv")
    manifest["direct_compact"]=digest(TREE/"crates/render/shaders/direct_compact.spv")
    manifest["p610"]=digest(TREE/"crates/render/shaders/p610.spv")
    manifest["p64_pathtrace"]=previous["pathtrace"]
    if previous["commit"]!=COMMIT or previous["pathtrace"]!=manifest["pathtrace"]:
        raise ValueError("upstream commit changed")
    parent=json.loads((PREVIOUS/"manifest.json").read_text())
    for key in ("pathtrace","opaque_bounce","direct_compact","p610"):
        if parent[key]!=manifest[key]:
            raise ValueError(f"P6.10 shader changed: {key}")
    (BUILD/"manifest.json").write_text(json.dumps(manifest,indent=2))
    print(EXE, manifest["exe"])


if __name__=="__main__":
    main()
