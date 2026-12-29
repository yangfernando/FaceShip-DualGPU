"""Private P5 settings-menu acceptance run. CPU-only replay of evidence with --check."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import re
import subprocess
import sys


HERE = Path(__file__).resolve().parent


def load(name):
    spec = importlib.util.spec_from_file_location("_p5_menu_" + name, HERE/(name+".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


previous = sys.modules.get("build")
old_path = sys.path.copy()
try:
    sys.modules["build"] = load("build")
    run = load("run")
finally:
    sys.path[:] = old_path
    if previous is None:
        sys.modules.pop("build",None)
    else:
        sys.modules["build"] = previous


def require(ok, message):
    if not ok:
        raise ValueError(message)


def key_script(down, start, step, both):
    presses = ["accept"] + ["down"]*down + ["right"]
    if both:
        presses += ["down","right"]
    presses += ["back","back"]
    return ",".join(f"{start+n*step:.3f}:{key}" for n,key in enumerate(presses))


def verify(folder):
    plan = json.loads((folder/"plan.json").read_text(encoding="utf-8"))
    path = folder/"mgpu.txt"
    env = plan["env"]
    require(env["SB4_P5_PROFILE"] == str(path) and not path.is_symlink(),
            "profile escaped the run directory")
    log = (folder/"game.log").read_text(encoding="utf-8",errors="replace")
    run.baseline.verify_stop(int((folder/"exit.txt").read_text()),log)
    keys = [line for line in log.splitlines() if line.startswith("[menu] SB4_MENU_KEYS:")]
    labels = re.findall(r'last labelled: "([^"]*)"', "\n".join(keys))
    require(not any(tag in log for tag in ("[crash]", "[p5-profile] saved=0", "panicked at",
            "path tracing is off", "[p3-error]", "[p5-error]")), "menu or renderer failure")
    require(path.is_file(), f"no profile written. Last focused labels: {labels[-7:]}")
    changes = run.events(log,"profile")
    require(changes and all(row.get("saved")=="1" for row in changes), "missing save evidence")
    # This is a private importlib instance of the production parser. Neither
    # the user's path nor a synthetic settings reader is used during validation.
    run.profile_path = lambda: path
    prefs = run.read_profile()
    parsed = run.parse(["--profile"])
    require((parsed.single,parsed.paths,parsed.bounces,parsed.pref_split,parsed.pref_adaptive) ==
            (True,prefs["paths"],prefs["bounces"],56,1), "next-start parse mismatch")
    require(prefs["mode"]=="single" and prefs["split"]==56 and prefs["adaptive"]==1,
            "unexpected preference changed")
    changed = [key for key,base in (("paths",2),("bounces",4)) if prefs[key]!=base]
    require(changed and all(prefs[key] == {"paths":3,"bounces":5}[key] for key in changed),
            f"expected one slider step. Got {prefs}")
    if plan["both"]:
        require(changed == ["paths","bounces"], "both sliders were requested")
    require(all({"paths":"Paths per sample","bounces":"Light bounces"}[k] in labels for k in changed),
            f"missing focused label. Last labels: {labels[-7:]}")
    require(all(changes[-1].get(k)==str(v) for k,v in prefs.items()), "file differs from last save log")
    require(f"saves in {folder/'nand'}" in log, "private NAND not confirmed")
    require("[closing] the save is whole on disk" in log, "missing clean shutdown")
    return dict(passed=True, changed=changed, preferences=prefs, writes=changes, labels=labels,
                next_start=dict(single=parsed.single,paths=parsed.paths,bounces=parsed.bounces),
                hashes={name:run.digest(folder/name) for name in ("plan.json","game.log","exit.txt","mgpu.txt")})


def launch(folder, a):
    folder.mkdir(exist_ok=False)
    (folder/"nand").mkdir()
    manifest = json.loads((run.BUILD/"manifest.json").read_text(encoding="utf-8"))
    require(run.digest(run.EXE)==manifest["exe"], "wrong P5 binary")
    disc = run.ROOT/"inputs/DATA"
    info = run.baseline.check_disc(disc)
    require(info["dol_sha256"]=="abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281","wrong input")
    profile = folder/"mgpu.txt"
    require(not profile.exists(), "profile must be created by the game")
    args = run.parse([folder.name,"--route","title","--single","--width","1280","--paths","2",
                      "--bounces","4","--seconds",str(a.seconds)])
    config = run.settings(args)
    (folder/"settings.toml").write_text(config,encoding="utf-8")
    script = run.baseline.parse_args([folder.name,"--mode","timing","--disc",str(disc),
        "--game",str(run.EXE),"--seconds",str(a.seconds),"--width","1280","--rate","1",
        "--paths","2","--stick","0,0@f0"])
    cmd,env = run.baseline.launch_args(script,folder)
    cmd = run.window_args(cmd,args)+["-v"]
    require("--background" in cmd and cmd[cmd.index("--settings")+1]==str(folder/"settings.toml")
            and cmd[cmd.index("--nand")+1]==str(folder/"nand"), "unsafe test route")
    env.update(SB4_MENU="graphics", SB4_MENU_KEYS=key_script(a.down,a.start,a.step,a.both),
               SB4_P5_PROFILE=str(profile), SB4_P5_PREF_MODE="single", SB4_P5_PREF_SPLIT="56",
               SB4_P5_PREF_ADAPTIVE="1", SB4_P5_FG="0", SB4_P5_LOG="1", SB4_P4_BOUNCES="4", SB4_P2_SPLIT="0")
    run.baseline.save(folder/"plan.json",dict(command=cmd,env=env,settings=config,input=info,
                      exe_sha256=manifest["exe"],both=a.both))
    clean = {k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
    clean.update(env)
    with (folder/"game.log").open("xb") as file:
        proc = subprocess.run(cmd,cwd=folder,env=clean,stdout=file,stderr=subprocess.STDOUT,
                              timeout=a.seconds+45,check=False)
    (folder/"exit.txt").write_text(str(proc.returncode),encoding="ascii")
    require(run.digest(run.EXE)==manifest["exe"], "binary changed during test")


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument("id")
    parser.add_argument("--check", action="store_true",help="only recheck existing evidence")
    parser.add_argument("--seconds",type=int,choices=range(15,21),default=18)
    parser.add_argument("--down",type=int,choices=range(14,18),default=15,
                        help="number of down presses after entering Graphics")
    parser.add_argument("--both",action="store_true",help="advance both adjacent sliders")
    parser.add_argument("--start",type=float,default=4.0,help="initial menu delay in seconds")
    parser.add_argument("--step",type=float,default=0.25,help="interval between presses in seconds")
    a = parser.parse_args(argv)
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",a.id) and not a.id.lower().endswith("-play-data"),
            "choose a private test ID")
    require(1<=a.start<=8 and 0.15<=a.step<=0.4 and a.start+(a.down+6)*a.step<a.seconds-1,
            "invalid menu timing")
    root = (run.ROOT/"runs").resolve()
    folder = root/a.id
    require(folder.resolve().parent==root and not folder.is_symlink(),"invalid run folder")
    if not a.check:
        launch(folder,a)
    report = verify(folder)
    if not a.check:
        run.baseline.save(folder/"menu-check.json",report)
    elif (folder/"menu-check.json").exists():
        require(json.loads((folder/"menu-check.json").read_text(encoding="utf-8"))==report,"saved evidence mismatch")
    print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,IndexError,subprocess.TimeoutExpired) as error:
        sys.exit(f"FAIL: {error}")
