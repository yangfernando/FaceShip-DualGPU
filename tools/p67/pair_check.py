"""Correlate optional pairing work with the same live decisions, without taking driver time."""
from collections import Counter
import statistics

def evaluate(path,options,report):
    enabled=options.get('pair',False)
    if report.get("pair")!=enabled:
        raise ValueError("pair selection differs")
    eligible=[]
    counts=Counter()
    copy=[]
    last=0
    with path.open(encoding="utf-8",errors="replace") as stream:
        for line in stream:
            if not line.startswith(("[p67-pair] ","[p67-motion-copy] ")):continue
            r=dict(t.split("=",1) for t in line.strip().split()[1:])
            frame=int(r["game_frame"])
            if line.startswith("[p67-motion-copy] "):
                if frame>=4500:
                    copy.append(int(r['copy_us']))
                continue
            if int(r["enabled"])!=int(enabled) or frame<last or r['source'] not in ("sync","upstream","none","ahead"):
                raise ValueError("invalid pairing state")
            last=frame
            if r["source"]=="ahead" and (not enabled or r["eligible"]!="1"):
                raise ValueError("ineligible or unsolicited reuse")
            if frame>=4500 and r['eligible']=='1':
                counts[r["source"]]+=1
                eligible.append(tuple(int(r[k]) for k in ("pair_us","motion_us","prefetch_us")))
    if eligible and min(map(min,eligible))<0:
        raise ValueError("negative elapsed time")
    def stats(x):
        return dict(n=len(x),median=statistics.median(x),mean=statistics.fmean(x)) if x else dict(n=0)
    return dict(enabled=enabled,observed_eligible=len(eligible),sources=dict(counts),
                prefetch_used=counts["ahead"],pair_us=stats([a for a,b,c in eligible]),
                motion_us=stats([b for a,b,c in eligible]),prefetch_us=stats([c for a,b,c in eligible if c]),
                motion_copy_us=stats(copy))

