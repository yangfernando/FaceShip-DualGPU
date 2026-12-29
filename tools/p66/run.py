"""Only diagnostic scripted runs. Never use a player save or alter game settings."""
import argparse
import importlib.util
import json
from pathlib import Path
import build

spec=importlib.util.spec_from_file_location('p66_live_driver',build.P64/'run.py')
driver=importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)
if driver.EXE!=build.EXE:
    raise RuntimeError("incorrect diagnostic driver")
ORIG=driver.baseline.launch_args

def main():
    parser=argparse.ArgumentParser(description=__doc__,allow_abbrev=False)
    parser.add_argument('id')
    parser.add_argument('--route',choices=driver.ROUTES,default='cove')
    parser.add_argument('--seconds',type=int,default=128)
    parser.add_argument('--width',type=int,default=3840,choices=[1280,1920,3840])
    parser.add_argument('--paths',type=int,default=4,choices=[1,2,4,8])
    parser.add_argument('--split',type=int,default=54)
    parser.add_argument('--frames',type=int,nargs='+')
    parser.add_argument('--control',action="store_true",help="disable added diagnostic timers")
    parser.add_argument('--calibrate',action=argparse.BooleanOptionalAction,default=True)
    parser.add_argument('--pace',choices=['off','observe','immediate'],default='off',
                        help="live-only start-time diagnosis, not a gameplay setting")
    opt=parser.parse_args()
    if opt.frames and opt.pace!='off':
        parser.error('clock experiments must not be mixed with verification captures')
    args=[opt.id,'--require-dual','--route',opt.route,'--width',str(opt.width),'--paths',str(opt.paths),
          '--bounces','4','--rate','1','--adaptive','--split',str(opt.split),'--seconds',str(opt.seconds)]
    if opt.frames:
        args+=['--frames',*map(str,opt.frames)]
    else:
        args+=['--interpolate']
    a=driver.parse(args)
    def launch_args(script,out):
        cmd,flags=ORIG(script,out)
        if opt.pace!='off':
            flags['SB4_P66_PACE']=opt.pace
        if not opt.control:
            flags.update(SB4_P66='1',SB4_P66_CALIBRATE=str(int(opt.calibrate)))
        if not opt.frames and opt.route!='title':
            if opt.route=="cove":
                cmd.extend(["--stick","0,0@f4440"])
            for index in range(4500,15301,180):
                cmd.extend(["--press",f"A@f{index}"])
        return cmd,flags
    driver.baseline.launch_args=launch_args
    try:
        driver.launch(a)
    finally:
        driver.baseline.launch_args=ORIG
    folder=build.ROOT/"runs"/opt.id
    counts={}
    for line in (folder/"game.log").open(encoding="utf-8",errors="replace"):
        if line.startswith("[p66-"):
            key=line.split()[0]
            if "error" in key or "probe" in key:
                raise RuntimeError(line)
            counts[key]=counts.get(key,0)+1
    if bool(counts.get("[p66-pace]"))!=(opt.pace!="off"):
        raise RuntimeError("pace observer mismatch")
    if opt.control:
        if set(counts)-{"[p66-pace]"}: raise RuntimeError("unexpected diagnostic markers in control")
    else:
        traces=json.loads((folder/"report.json").read_text(encoding="utf-8"))["plans"]
        if not counts.get("[p66-cpu]") or not traces or any(
                counts.get(k)!=traces*2 for k in ("[p66-queue]","[p66-gpu]")):
            raise RuntimeError(f"incomplete diagnostics: {traces} vs {counts}")
    print("diagnostics",counts)


if __name__=="__main__":
    main()
