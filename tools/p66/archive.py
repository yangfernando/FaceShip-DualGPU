"""Assemble the diagnostic controls, matched frame windows and per-device measurements."""
import argparse
import csv
import json
from pathlib import Path
import baseline as b
from baseline import read, require, sha

HOME=Path(__file__).resolve().parents[2]
RUNS=HOME/'runs'
OUT=RUNS/'p66-summary'


def compare_live(entries):
    windows={}
    captures={}
    plans={}
    for item in entries:
        name=item['id']
        mode=item.get("pace_probe",{}).get('mode')
        if not mode:continue
        folder=RUNS/name
        plan=read(folder/'plan.json')
        require(item["exe_sha256"]==plan["exe_sha256"] and plan["env"]["SB4_P66_PACE"]==mode,"mode mismatch")
        plans[mode]=plan
        r=read(folder/'diagnostics.json')
        require(r['hashes']['game.log']==sha(folder/'game.log') and r['window']==item['window'],
                "unmatched timeline")
        w=item["window"]
        require(w['counts']['interpolated']==w['counts']['reused']==w['counts']['unshown']==0 and
                w['counts']['shown']==w['counts']['unique_presented_games']==w['counts']['traced'],
                "comparison requires native one-picture mode")
        n=(w['end_exclusive_us']-w['start_us'])
        _,shown,_,_,_=b.read_live(folder,w["first_game"],n)
        captures[mode]=shown
        probe=item['pace_probe']
        windows[mode]=dict(id=name,logic_hz=w["logic"]["hz"],present_hz=w["present"]["hz"],
            interval=w["present"]["interval_us"],frames=w['counts'],eligible=probe['eligible'],
            primary_gpu_coverage_us=r["primary_coverage_us"],calibration=r["calibration"],
            cpu_gpu_us=r["stages"]["live"],hashes=r["hashes"])
    a,c=plans["observe"],plans["immediate"]
    require(all(a[k]==c[k] for k in ("exe_sha256","settings","input","build")),"different configurations")
    require({k:v for k,v in a["options"].items() if k!="id"}==
            {k:v for k,v in c["options"].items() if k!="id"},"different options")
    require({k:v for k,v in a["env"].items() if k!="SB4_P66_PACE"}==
            {k:v for k,v in c["env"].items() if k!="SB4_P66_PACE"},"changed variable")
    cmd=lambda d:[token.replace(d["options"]["id"],"case") for token in d["command"]]
    require(cmd(a)==cmd(c),"different input script")
    count=min(map(len,captures.values()))
    paired={}
    for mode,r in captures.items():
        rows=r[:count]
        require([d['game_frame'] for d in rows]==list(range(4500,4500+count)), "missing game frame")
        paired[mode]=dict(first=4500,last=4499+count,n=count,
             hz=b.intervals([d['stamp_us'] for d in rows])["hz"],metrics=b.summary(rows[1:]))
    return dict(controlled=windows,matched_frame_numbers=paired,
                delta_pct=100*(windows["immediate"]["present_hz"]/windows["observe"]["present_hz"]-1))


def frozen(name):
    folder=RUNS/name
    d=read(folder/"diagnostics.json")
    c=read(folder/"comparison.json")
    require(sha(folder/"game.log")==d["hashes"]["game.log"] and c["diagnostic_only"],"incorrect frozen run")
    stages={}
    for k,item in c["blocks"].items():
        probe=k in ("reference","hit_guide","no_shadow")
        stages[k]=dict(diagnostic_replay=probe,median_fps=None if probe else item["median"],
                   timings_us=d["stages"].get(k,{}))
    samples={k:stages[k]['timings_us']['primary']['gpu']['probe']['p50']
             for k in ('reference','hit_guide','no_shadow')}
    return dict(id=name,exe=d["exe"],scene=c["scene"],stages=stages,
                split_vs_whole=c["split_vs_whole"],instrumentation_pct=c["instrumentation_pct"],
                probe_medians_us=samples,
                shadow_delta_us=samples['reference']-samples['no_shadow'],
                remote_delta_us=samples['reference']-samples['hit_guide'],hashes=d["hashes"])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixed",nargs="+",default=["p66-cove-fixed-01","p66-cove-fixed-02"])
    parser.add_argument("--output",default="diagnosis.json")
    args=parser.parse_args()
    require(all(Path(x).name==x and x not in (".","..") for x in [*args.fixed,args.output]),"invalid path")
    data=compare_live(read(OUT/"ab-pace.json")["runs"])
    data["frozen"]=[frozen(name) for name in args.fixed]
    data['units']="microseconds except rates, percentages, counts and explicit units"
    result=OUT/args.output
    if result.exists():
        require(read(result)==data,"refusing to overwrite a different summary")
    else:
        with result.open("x",encoding="utf-8") as file:
            json.dump(data,file,indent=2,allow_nan=False)
    for k,d in data["matched_frame_numbers"].items():
        print(k,d["first"],d["last"],d["hz"],{k:d["metrics"][k]["mean"] for k in
            ("draws","gpu_us","gpu_outer_gap_us","worker_dispatch_us")})
    print("live percent change",data["delta_pct"])
    for f in data["frozen"]:
        print(f["id"],f["probe_medians_us"],f["instrumentation_pct"])

if __name__=="__main__":
    main()
