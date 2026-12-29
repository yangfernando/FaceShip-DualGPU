"""Run or replay a private foreground FG check. Does not read the user's save."""
import argparse
import json
import re
import statistics
import sys

import run


def inspect(folder):
    log=(folder/"game.log").read_text(encoding="utf-8",errors="replace")
    report=json.loads((folder/"report.json").read_text(encoding="utf-8"))
    options=json.loads((folder/"plan.json").read_text(encoding="utf-8"))["options"]
    factor=options["fg"]
    if factor not in (2,3,4) or not options["dlss_debug"]:
        raise ValueError("This check needs an FG run with --dlss-debug")
    focus={int(e["seq"]) for e in run.events(log,"focus") if e["foreground"]=="1"
           and e["visible"]=="1" and e["minimized"]=="0"}
    rows=run.events(log,"present")
    active=[int(p["reported"]) for p in rows if int(p["seq"]) in focus and
            p["fg"]==p["armed"]=="1" and p["status"]=="0"]
    steady=active[30:]
    reason="No foreground samples. Click the game window during the check." if not focus else "Too few foreground FG samples."
    median=statistics.median(steady) if steady else None
    average=statistics.mean(steady) if steady else None
    if len(steady)>=120:
        reason="Configured multiplier was not sustained."
        if median==factor and abs(average-factor)<=0.15:
            reason=None if report["passed"] and report["dual"] else "Runtime validation failed."
    data=dict(passed=not reason,requested=factor,presentations=len(rows),foreground_samples=len(focus),
              foreground_valid=len(active),steady_samples=len(steady),median=median,average=average,
              reason=reason,driver_unfocused="DLSS-G disabled: window not focused" in log)
    run.baseline.save(folder/"fg-check.json",data)
    print(folder)
    print(json.dumps(data,indent=2))
    return not reason


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fg",type=int,choices=(2,3,4),default=2)
    parser.add_argument("--check",help="replay an existing diagnostic run")
    opt=parser.parse_args()
    name=opt.check
    if name is None:
        a=run.parse(("--route title --require-dual --adaptive --local-worker --split 56 "
                     "--width 1920 --rate 1 --foreground --dlss-debug --upscale rr "
                     "--seconds 22 --fg "+str(opt.fg)).split())
        name=a.id
        print("Please click the FaceShip window and keep it in front until the check ends.",flush=True)
        try:
            run.launch(a)
        except ValueError as exc:
            print(exc)
            if not (run.ROOT/"runs"/name/"game.log").is_file():
                return False
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}",name):
        raise ValueError("invalid run ID")
    return inspect(run.ROOT/"runs"/name)


if __name__=="__main__":
    try:
        sys.exit(0 if main() else 1)
    except (ValueError,OSError,KeyError) as error:
        sys.exit(f"FAIL: {error}")
