"""P5 lifecycle check. Two isolated title launches share a private copy of a known save."""
import argparse
import csv
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

import run

RUNS=run.ROOT/"runs"
SEED=RUNS/"p4next-sky-02/nand"
SAVE=Path("title/00010000/53423445/data/GameData.bin")


def require(ok,msg):
    if not ok:
        raise ValueError(msg)


def saved(nand):
    path=nand/SAVE
    require(path.resolve().is_relative_to(nand.resolve()) and path.is_file(),"missing isolated GameData.bin")
    data=path.read_bytes()
    require(len(data)==12448 and int.from_bytes(data[12:16],"big")==len(data)
            and data[16:20]==b"user","unexpected save header or length")
    require(path.with_name("banner.bin").is_file() and not list(nand.rglob("*.writing")),
            "incomplete NAND write or missing banner")
    return dict(bytes=len(data),sha256=run.digest(path))


def resize(proc):
    # Only the just-created child process, never a foreground-window heuristic.
    user=C.WinDLL("user32",use_last_error=True)
    def api(name,ret,*args):
        fn=getattr(user,name)
        fn.restype,fn.argtypes=ret,args
        return fn
    find=api("FindWindowExW",W.HWND,W.HWND,W.HWND,W.LPCWSTR,W.LPCWSTR)
    owner=api("GetWindowThreadProcessId",W.DWORD,W.HWND,C.POINTER(W.DWORD))
    bounds=api("GetWindowRect",W.BOOL,W.HWND,C.POINTER(W.RECT))
    client=api("GetClientRect",W.BOOL,W.HWND,C.POINTER(W.RECT))
    change=api("SetWindowPos",W.BOOL,W.HWND,W.HWND,C.c_int,C.c_int,C.c_int,C.c_int,W.UINT)
    dpi=api("SetThreadDpiAwarenessContext",W.HANDLE,W.HANDLE)
    def ours(hwnd):
        pid=W.DWORD()
        return proc.poll() is None and owner(hwnd,C.byref(pid)) and pid.value==proc.pid
    def size(hwnd,fn):
        r=W.RECT()
        require(ours(hwnd) and fn(hwnd,C.byref(r)), "window lost or process mismatch")
        return r.right-r.left,r.bottom-r.top
    old=dpi(C.c_void_p(-4))
    try:
        hwnd=None
        while True:
            hwnd=find(None,hwnd,"SB4RecompWindow",None)
            require(hwnd,"no FaceShip test window")
            if ours(hwnd):
                break
        view=find(hwnd,None,"SB4RecompView",None) or hwnd
        outer=size(hwnd,bounds)
        initial=size(view,client)
        require(initial==(1280,720),"unexpected test client size")
        observed=[initial]
        for w,h in ((960,540),initial):
            require(ours(hwnd) and change(hwnd,None,0,0,w+outer[0]-initial[0],h+outer[1]-initial[1],
                                         0x4000|0x10|0x04|0x02),"resize failed")
            until=time.monotonic()+1.5
            while time.monotonic()<until and size(view,client)!=(w,h):
                time.sleep(.025)
            observed.append(size(view,client))
            require(observed[-1]==(w,h),"client did not resize")
            time.sleep(.7)
        return observed
    finally:
        if old:
            dpi(old)


def verify(log,first):
    require(not any(k in log for k in ("[crash]", "[p3-error]", "[p41-error]", "[p2-error]",
            "[local-error]", "[p5-fg-error]", "path tracing is off","a write was never finished")),
            "render or save error")
    require("[p3-ready]" in log and "[p3-bridge]" in log and
            all(f"reason=normal role={role} pci={pci} drained=true" in log
                for role,pci in (("primary","01:00.0"),("worker","03:00.0"))) and
            "[closing] the save is whole on disk:" in log, "incomplete shutdown")
    opens=re.findall(r"^\[ios\] open (\S*GameData\.bin) -> (\d+)$",log,re.M)
    ticks=run.events(log,"logic")
    presents=run.events(log,"present")
    require(len(ticks)>=120 and any(x["interpolated"]=="1" for x in presents),
            "insufficient logic or native interpolation")
    result=dict(save_opens=len(opens),logic=len(ticks),presents=len(presents),
                interpolated=sum(int(x["interpolated"]) for x in presents))
    if first:
        pause="[hold] the game holds still (the settings menu is open)"
        require(pause in log,"no menu hold")
        before,held=log.split(pause,1)
        resumed=re.search(r"\[hold\] the game goes on after ([\d.]+) s",held)
        require(resumed and 1.0<=float(resumed[1])<=4.0,"no matching menu resume")
        pre=run.events(before,"logic")
        post=run.events(held[resumed.end():],"logic")
        during=run.events(held[:resumed.start()],"logic")
        require(len(pre)>=30 and len(post)>=30 and len(during)<=3,"logic did not pause/resume")
        delta=(int(post[0]["us"])-int(pre[-1]["us"]))/1e6
        require(delta>=1.0 and abs(delta-float(resumed[1]))<1.0,"no measured logic pause")
        result.update(hold_seconds=float(resumed[1]),logic_gap_seconds=delta,
                      held_ticks=len(during),before=len(pre),after=len(post))
    return result


def launch(folder,nand,seconds,first,window,manifest):
    folder.mkdir()
    a=run.parse([folder.name,"--route","title","--require-dual","--width","1280",
                 "--foreground","--interpolate","--native-hz","120","--seconds",str(seconds)])
    disc=run.ROOT/"inputs/DATA"
    info=run.baseline.check_disc(disc)
    require(info["dol_sha256"]=="abea6b0c498c4af90b17cfa08d54a01781186f097bee3e0761dbfb4838cbc281","wrong input")
    require(run.digest(run.EXE)==manifest["exe"],"P5 executable changed")
    probe=run.preflight(a,folder)
    config=run.settings(a)
    (folder/"settings.toml").write_text(config,encoding="utf-8")
    script=run.baseline.parse_args([folder.name,"--mode","timing","--disc",str(disc),
        "--game",str(run.EXE),"--seconds",str(seconds),"--width","1280","--rate","1",
        "--press","A@f530","--press","B@f530","--stick","0,0@f0"])
    cmd,flags=run.baseline.launch_args(script,folder)
    cmd[cmd.index("--nand")+1]=str(nand)
    cmd=run.window_args(cmd,a)+["-v"]
    require("--background" not in cmd,"upstream exempts background runs from all menu holds")
    flags.update(SB4_P2_MIRROR="1",SB4_P3="1",SB4_P41_MODE=a.transfer,
                 SB4_P2_SPLIT=str(a.split),SB4_P5_FG="0",SB4_P5_LOG="1",
                 SB4_P5_NATIVE_HZ="120",SB4_P4_BOUNCES=str(a.bounces))
    if first:
        flags["SB4_MENU_TOGGLE"]="5,7"
    before=saved(nand)
    run.baseline.save(folder/"plan.json",dict(options=vars(a),command=cmd,env=flags,
                      input=info,save_before=before,settings=config,probe=probe,exe_sha256=manifest["exe"]))
    clean={k:v for k,v in os.environ.items() if not k.upper().startswith("SB4_")}
    clean.update(flags)
    sizes=None
    with (folder/"game.log").open("xb") as file:
        with subprocess.Popen(cmd,cwd=folder,env=clean,stdout=file,stderr=subprocess.STDOUT) as proc:
            try:
                if window:
                    time.sleep(4)
                    sizes=resize(proc)
            finally:
                try:
                    code=proc.wait(timeout=seconds+35)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
    log=(folder/"game.log").read_text(encoding="utf-8",errors="replace")
    require(run.digest(run.EXE)==manifest["exe"] and f"saves in {nand}" in log,"binary or NAND mismatch")
    run.baseline.verify_stop(code,log)
    result=dict(dual=True,exit_code=code,save_before=before,save_after=saved(nand),resize=sizes,
                **run.baseline.trace_report(log))
    result.update(verify(log,first))
    result["budget"]=run.check_budget(log,a,True)
    run.verify_runtime(log,a,result)
    result["hashes"]={f:run.digest(folder/f) for f in ("game.log","frames.csv","plan.json")}
    if window:
        with (folder/"frames.csv").open(newline="",encoding="utf-8") as file:
            result["recreated"]=sum(int(r["recreate_us"])>0 for r in csv.DictReader(file))
        require(result["recreated"]>=2,"missing swapchain recreations")
    run.baseline.save(folder/"report.json",result)
    return result


def main(argv):
    p=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    p.add_argument("id")
    p.add_argument("--seconds",type=int,default=15)
    p.add_argument("--resize",action="store_true",help="resize only the second test process")
    args=p.parse_args(argv)
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",args.id) and 15<=args.seconds<=120,
            "invalid ID or duration")
    manifest=json.loads((run.BUILD/"manifest.json").read_text(encoding="utf-8"))
    out=RUNS/args.id
    out.mkdir(exist_ok=False)
    source=saved(SEED)
    summary=dict(passed=False,source=source,exe=manifest["exe"])
    try:
        nand=out/"nand"
        shutil.copytree(SEED,nand,ignore=shutil.ignore_patterns(".in-use"))
        require(saved(nand)==source,"NAND seed mismatch")
        first=summary["first"]=launch(out/"first",nand,args.seconds,True,False,manifest)
        second=summary["restart"]=launch(out/"restart",nand,args.seconds,False,args.resize,manifest)
        require(first["save_before"]==source and first["save_after"]==second["save_before"],
                "restart failed to reuse the private save")
        summary["source_unchanged"]=saved(SEED)==source
        require(summary["source_unchanged"],"source changed")
        summary["open_verified"]=bool(first["save_opens"] and second["save_opens"])
        require(summary["open_verified"],"GameData.bin not observed in both IOS open logs")
        summary["passed"]=True
    except Exception as exc:
        summary["error"]=str(exc)
        raise
    finally:
        run.baseline.save(out/"session.json",summary)
    print(out/"session.json")


if __name__=="__main__":
    try:
        main(sys.argv[1:])
    except (OSError,ValueError,TypeError,KeyError,subprocess.TimeoutExpired) as exc:
        sys.exit(f"FAIL: {exc}")
