"""Run P6.4 in a fresh test NAND. Collect scene witnesses outside the three-minute soak window."""
from pathlib import Path
import argparse
import csv
import json
import re
import sys
import time
import subprocess
import threading
import os

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent/"p64"))
import run

ROUTES={
    'cove':(4200,[3800,4200,4380]),
    'lava':(4200,[3900,4200]),
    'hub':(3600,[3360,3600,3840]),
    'sky':(4000,[2580,3050,3420,3800,4000]),
}
PRESENT=re.compile(rb"^\[p5-present\] seq=(\d+) us=(\d+) game_frame=(\d+) ",re.M)
def tick(folder):
    with (folder/"game.log").open("rb") as f:
        f.seek(max(0, f.seek(0,2)-65536))
        rows=PRESENT.findall(f.read())
        return tuple(map(int,rows[-1])) if rows else (0,0,0)

def observe(folder,when,soak,stop,errors):
    asked=finished=False
    began=None
    next_sample=0
    with (folder/"sensors.csv").open("x",encoding="utf-8",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(["seq","us","game_frame","gpu","pci","memory_mib","busy_pct","temp_c","watts"])
        while not stop.wait(.12 if not asked else .75):
            if not (folder/"game.log").is_file(): continue
            seq,us,game=tick(folder)
            if not asked and game>=when:
                # The game's own one-shot PNG command. Never send input or a warp.
                with (folder/"capture.tmp").open("x",encoding="ascii") as f:
                    f.write("shot scene.png\n")
                (folder/"capture.tmp").rename(folder/"control.txt")
                asked=True
            if soak and game>=4500 and began is None:
                began=us
            if soak and began is not None and not finished and us-began >= 184_000_000:
                with (folder/"final.tmp").open("x",encoding="ascii") as f:
                    f.write("shot end.png\n")
                (folder/"final.tmp").rename(folder/"control.txt")
                finished=True
            if soak and seq>0 and time.monotonic()>=next_sample:
                next_sample=time.monotonic()+3
                try:
                    query=subprocess.run(["nvidia-smi","--query-gpu=index,pci.bus_id,memory.used,utilization.gpu,temperature.gpu,power.draw",
                        "--format=csv,noheader,nounits"],check=True,capture_output=True,timeout=6,
                        text=True,creationflags=subprocess.CREATE_NO_WINDOW)
                    samples=list(csv.reader(query.stdout.splitlines(),skipinitialspace=True))
                    if len(samples)!=2 or not all(len(r)==6 for r in samples):
                        raise ValueError("unexpected nvidia-smi rows")
                    for row in samples:
                        writer.writerow([seq,us,game,*row])
                    stream.flush()
                except (ValueError,OSError,subprocess.SubprocessError) as e:
                    errors.append(str(e))

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("id")
    parser.add_argument("--route",choices=ROUTES,required=True)
    parser.add_argument("--mode",choices=["raw","soak"],required=True)
    parser.add_argument("--seconds",type=int)
    args=parser.parse_args()
    frame,samples=ROUTES[args.route]
    soak=args.mode=="soak"
    seconds=args.seconds or (280 if soak else 90)
    cli=[args.id,"--require-dual","--route",args.route,"--width","3840","--rate","1","--paths","4",
         "--bounces","4","--split","54","--adaptive","--seconds",str(seconds)]
    cli+=(["--interpolate"] if soak else ["--frames",*map(str,samples)])
    opt=run.parse(cli)
    target=run.ROOT/"runs"/opt.id
    if target.exists():
        raise FileExistsError(target)
    original=run.baseline.launch_args
    def scene_command(a,out):
        cmd,flags=original(a,out)
        if soak:
            if args.route=="cove":
                cmd.extend(["--stick","0,0@f4440"])
            for index in range(4500,15301,180):
                cmd.extend(["--press",f"A@f{index}"])
        flags["SB4_CTL"]=str(out/"control.txt")
        return cmd,flags
    run.baseline.launch_args=scene_command
    stop=threading.Event()
    errors=[]
    def monitor():
        try:
            observe(target,frame-48,soak,stop,errors)
        except Exception as e:
            errors.append(repr(e))
    def start_after_creation():
        while not stop.wait(.05):
            if (target/"plan.json").is_file():
                monitor()
                return
    watcher=threading.Thread(target=start_after_creation,daemon=True)
    watcher.start()
    try:
        run.launch(opt)
    finally:
        stop.set()
        watcher.join(8)
        run.baseline.launch_args=original
        if target.exists():
            run.baseline.save(target/"monitor.json",dict(mode=args.mode,request_at=frame-48,
                 errors=errors,witness=(target/"scene.png").is_file(),end_witness=(target/"end.png").is_file(),sensor_period_s=3 if soak else None))
    if not (target/"scene.png").is_file():
        raise ValueError("no scene witness")
    if errors:
        print("Sensor warnings:",errors[:2])

if __name__=="__main__":
    main()
