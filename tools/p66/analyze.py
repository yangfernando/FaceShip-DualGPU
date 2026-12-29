"""Join P6.6 CPU/queue and GPU traces by device, trace and slot. Time units: us."""
import argparse
import bisect
from collections import defaultdict, Counter
import csv
import json
import math
from pathlib import Path
import re
import sys

import baseline as b
import cpu, gpu, pace_probe
from baseline import require, dist, fields, sha, read

ROOT=Path(__file__).resolve().parents[2]
RUNS=ROOT/'runs'
PROBES={'reference':1,'hit_guide':2,'no_shadow':3}


def diff(a,b,bits,period):
    """Signed a - b, modulo the valid GPU bits."""
    half=1<<(bits-1)
    return ((a-b+half)%(half*2)-half)*period/1000


def unique(d,key,v):
    require(key not in d,f'duplicate event {key}')
    d[key]=v


def parse_log(folder):
    host,device,transfer,bridge,probe,pacing,previous={}, {}, {}, {}, {}, {}, {}
    clocks=defaultdict(list)
    controls=defaultdict(Counter)
    draws={}
    primary=[]
    current='live'
    failures=('[p66-error]', '[p66-clock-error]', '[p3-error]', '[p4-error]', '[p41-error]', '[p62-error]',
              '[p63-error]', '[p64-error]', '[crash]', 'panicked at', 'VK_ERROR_DEVICE_LOST')
    with (folder/'game.log').open(encoding='utf-8',errors='replace') as log:
        for index,line in enumerate(log,1):
            require(not any(k in line for k in failures),f'bad event on line {index}')
            if line.startswith('[p64-stage] '):
                current=fields(line)['name']
            elif line.startswith('[p3-bridge] '):
                row=fields(line)
                unique(bridge, int(row['trace_frame']),row)
            elif line.startswith('[p66-pace] '):
                row=pace_probe.parse(line)
                unique(pacing,row['game_frame'],row)
            elif line.startswith('[p66-probe] '):
                row=fields(line)
                unique(probe,int(row['trace_frame']),row)
            elif line.startswith('[p66-gpu] '):
                row=gpu.parse(line)
                unique(device,(row['trace_frame'],row['worker']),row)
            elif line.startswith('[p66-'):
                row=cpu.parse(line)
                tag=row['tag']
                w=row['worker']
                if tag=='p66-clock':
                    require(row["end_us"]>=row["begin_us"] and row["deviation_ns"]>=0,"clock")
                    clocks[w].append(row)
                elif tag=='p66-queue':
                    unique(transfer,(row["trace_frame"],w),row)
                elif tag=='p66-cpu':
                    row['stage']=current
                    controls[current][w]+=1
                    if not w:
                        require(not primary or row['draw']>primary[-1]['draw'],"draw order")
                        primary.append(row)
                    if row["traced"]:
                        unique(host,(row["trace_frame"],w),row)
                    else:
                        require(not row["trace_frame"],"untraced host serial")
    require(host and host.keys()==device.keys(),"unmatched CPU and GPU trace sets")
    require(set(transfer)=={k for k,h in host.items() if h['stage'] not in ('single','whole')},"unmatched transfer")
    require(set(probe)=={n for (n,w),r in host.items() if w==0 and r['stage'] in PROBES},"wrong probe count")
    return host,device,transfer,bridge,probe,pacing,primary,clocks,controls


def pairs(q,k):
    lo,hi=q[k+"_begin_us"],q[k+"_end_us"]
    if isinstance(lo,int): lo,hi=[lo],[hi]
    require(len(lo)==len(hi) and all(0<=a<=z and bool(a)==bool(z) for a,z in zip(lo,hi)),k+" timestamps")
    return sum(z-a for a,z in zip(lo,hi))


def cpu_times(h,q):
    def span(first,last):
        a=h[first+"_us"]
        z=h[last+"_us"]
        require(0<=a<=z and bool(a)==bool(z),first+" / "+last)
        return z-a
    t=dict(render=span('entered','exit'),fence=pairs(h,'fence'),
           textures=pairs(h,'textures'),geometry=span('textures_end','geometry_end'),
           metadata=span('geometry_end','resources_end'),acquire=pairs(h,'acquire'),
           trace=pairs(h,'trace'),final_submit=pairs(h,'submit'),present=pairs(h,'present'),
           worker_inclusive=pairs(h,'worker'),readback=pairs(h,'copy'),
           uploads=h['uploads'],geometry_uploads=h['geometry_uploads'],commands=h['commands'])
    if q is not None:
        for k in ('worker','trace_frame','game_frame','slot','pci'):
            require(q[k]==h[k],"queue mismatch "+k)
        require(q["packets"]==5 and q['early']==1 and q["ring"]==(q["trace_frame"]-1)%3,"bad transfer plan")
        t['host_wait']=pairs(q,'wait')
        t['queue_submit']=sum(pairs(q,k) for k in ('graphics','dma','join','bounce','prefix'))
        first=q['graphics_begin_us'][0] if h['worker'] else q['prefix_begin_us']
        require(h["trace_begin_us"]<=first<=q["join_end_us"]<=h["trace_end_us"],"bridge outside trace")
        t['trace_before_submit']=first-h['trace_begin_us']
        t['trace_residual']=t['trace']-t['host_wait']-t['queue_submit']
        require(t['trace_residual']>=-5,"negative recording residual")
        t['entry_to_first_submit']=first-h['entered_us']
        for j,(a,z) in enumerate(zip(q['wait_begin_us'],q['wait_end_us'])):
            t['wait_packet_'+str(j)]=z-a
            require(z<=q['dma_begin_us'][j]<=q['dma_end_us'][j]<=q['join_end_us'],"DMA submission order")
        t['outside_wait_worker_and_submit']=t['render']-t['worker_inclusive']-t['host_wait']-t['queue_submit']-t['final_submit']
    return t


def gpu_times(h,g,pr):
    require(all(g[k]==h[k] for k in ('pci','worker','trace_frame','game_frame','slot')),"GPU identity")
    t=dict(g["times_us"])
    t["acceleration"]=t['blas']+t['tlas']
    t["pre"]=sum(t[k] for k in gpu.PASSES[:7])
    t["denoise"]=sum(t[k] for k in gpu.PASSES[8:])
    t["total"]=sum(t[k] for k in gpu.PASSES)
    if pr is not None:
        require(all(str(g[k])==pr[k] for k in ('pci','worker','game_frame','slot','trace_frame','seq','block','draw','bits'))
                and float(pr["period_ns"])==g["period_ns"] and int(pr["mode"])==PROBES[h["stage"]],"probe mismatch")
        start,end=int(pr["tick0"]),int(pr["tick1"])
        elapsed=diff(end,start,g["bits"],g["period_ns"])
        require(elapsed>0 and abs(elapsed-float(pr['probe_us']))<.001 and
                diff(start,g["ticks"][5],g["bits"],g["period_ns"])>=0 and
                diff(g["ticks"][6],end,g["bits"],g["period_ns"])>=0,"bad probe window")
        t['probe']=elapsed
        # The remaining interval includes restoring stats and the real pass.
        t['probe_cleanup_and_direct']=t['direct']-elapsed
    return t


def clock_quality(samples):
    require(samples,"missing calibration evidence")
    discrepancies=[]
    error=[]
    for i,c in enumerate(samples):
        error.append((c['end_us']-c['begin_us'])/2+c['deviation_ns']/1000+1)
        if i:
            prev=samples[i-1]
            require(c["trace_frame"]>prev["trace_frame"] and c["pci"]==prev["pci"],"clock order")
            discrepancy=(c['end_us']+c['begin_us']-prev['end_us']-prev['begin_us'])/2-diff(
                c['tick'],prev['tick'],c['bits'],c['period_ns'])
            discrepancies.append(abs(discrepancy))
    return dict(n=len(samples),anchor_uncertainty_us=dist(error),adjacent_residual_us=dist(discrepancies))


def summarize(rows):
    if not rows:return {}
    return {k:dist(r[k] for r in rows if k in r) for k in sorted(set().union(*(r.keys() for r in rows)))}



def mapped_end(clock,gpu_end_us):
    # Anchor this adapter only. The same sb4_perf::now_us() wraps each
    # calibration call, but the two GPU counter origins remain unrelated.
    return (clock["begin_us"]+clock["end_us"])/2+b.end_distance(
            clock["tick"],gpu_end_us,clock["bits"],clock["period_ns"])


def render_gap(r,q,frame,clock,pace):
    # Partition only the portion of the primary GPU frame interval outside
    # its outer timer. This is coverage by host activity, not measured GPU idle.
    end=mapped_end(clock,frame["gpu_end_us"])
    prior=end-frame["gpu_completion_us"]
    start=prior+max(0,frame["gpu_outer_gap_us"])
    points=[r["entered_us"],r["worker_begin_us"],r["worker_end_us"],q["prefix_begin_us"]]
    require(points==sorted(points),"render boundaries out of order")
    edges=[prior]+[min(start,max(prior,x)) for x in points]+[start]
    out={label:max(0,y-x) for label,x,y in zip(("before_renderer","primary_setup","worker_record",
                "primary_record","after_prefix_call"),edges,edges[1:])}
    out["outer_gap"]=start-prior
    out["prefix_to_gpu_start"]=start-q["prefix_begin_us"]
    out["completion_interval"]=frame["gpu_completion_us"]
    out["gpu_frame"]=frame["gpu_us"]
    if pace:
        out["hold_in_gap"]=max(0,min(start,pace["release_us"])-max(prior,pace["release_us"]-pace["held_us"]))
        out["pace_planned"]=pace["planned_us"]
        out["pace_applied"]=pace["applied_us"]
        out["pace_actual"]=pace["actual_us"]
    return out


def evaluate(name,start=4500,seconds=40):
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*",name),"invalid run")
    folder=RUNS/name
    plan,report=(read(folder/p) for p in ("plan.json","report.json"))
    require(plan["exe_sha256"]==plan["build"]["exe"] and report["passed"] and report["dual"]
            and plan["env"].get("SB4_P66")=="1" and plan["env"].get("SB4_P5_FG")=="0"
            and plan["build"]["pathtrace"]==read(ROOT/"build/p64/manifest.json")["pathtrace"]
            and not plan["options"].get("frames"),"wrong binary, budget, or failed launch")
    frozen=report.get('schema')=="faceship.p66.frozen.v1"
    hashes={k:sha(folder/k) for k in ("game.log","frames.csv","plan.json","report.json")}
    if frozen:
        require(all(report['digests'][k]==hashes[k] for k in ("game.log","frames.csv","plan.json")),
                "frozen evidence changed")
    host,device,transfers,bridges,probes,pace,primary,clocks,counts=parse_log(folder)
    clock_info={r:clock_quality(c) for r,c in clocks.items()}
    require(set(clock_info)=={0,1},"missing calibration")
    frames={}
    window=None
    if frozen:
        opts=plan["options"]
        n=opts["warmup"]+3*opts["draws"]
        require(not counts.get('plain') and counts['fixed'][1]==n and
                counts['whole'][0]==counts['single'][0]==n,"wrong stage sample count")
    else:
        raw,shown,logic,_,_=b.read_live(folder,start,seconds*1_000_000)
        window=b.live_window(raw,shown,logic,seconds*1_000_000)
        frames={r["trace"]:r for r in raw if "trace" in r}
        require(len(bridges)==report["plans"]==len(host)//2 and frames,"missing live submissions")
    pools=defaultdict(list)
    gaps=[]
    output_rows=[]
    visited=set()
    for (serial,role),h in host.items():
        g=device[serial,role]
        stage=h['stage']
        queue=transfers.get((serial,role))
        pro=probes.get(serial) if not role else None
        a=cpu_times(h,queue)
        x=gpu_times(h,g,pro)
        if queue:
            br=bridges[serial]
            require(int(br["game_frame"])==h["game_frame"] and
                    int(br['worker_f' if role else 'primary_f'])==h['slot'],"bridge mismatch")
            if role==0:
                other=host[serial,1]
                require(other['game_frame']==h['game_frame'] and
                        h["worker_begin_us"]<=other["entered_us"]<=other["exit_us"]<=h["worker_end_us"],
                        "missing paired CPU draw")
                a['worker_return']=h['worker_end_us']-other['exit_us']
        require(g["width"]==plan["options"]["width"] and g['paths']==plan["options"]["paths"]
                and g['bounces']==4 and g['rate']==1 and not g['audit'],"work or audit drift")
        if frozen:
            if stage=='live' or g['block']==0:continue
            require(g['seq'] and h['game_frame']==opts['frame'] and
                    g["seq"]==opts["warmup"]+(g['block']-1)*opts['draws']+g['draw']+1,"bad fixed tag")
        else:
            if serial not in frames:continue
            frame=frames[serial]
            require(frame['game_frame']==h['game_frame'] and h['draw']==frame['row']+1,"wrong live draw")
            if not role:
                visited.add(serial)
                if 'gpu_completion_us' in frame:
                    anchor=min(clocks[0],key=lambda c:abs(c["trace_frame"]-serial))
                    gap=render_gap(h,queue,frame,anchor,pace.get(h['game_frame']))
                    gaps.append(gap)
        label='worker' if role else 'primary'
        pools[stage,label,'cpu'].append(a)
        pools[stage,label,'gpu'].append(x)
        output_rows.append({"stage":stage,"device":label,"game":h["game_frame"],"trace":serial,
                "draw":h["draw"],"block":g['block'],**{"cpu_"+k:v for k,v in a.items()},
                **{"gpu_"+k:v for k,v in x.items()}})
    if not frozen:require(visited==set(frames),"unobserved trace")
    stats={}
    for (stage,role,kind),rows in pools.items():
        if frozen:require(len(rows)==opts["draws"]*3,"missing measured samples")
        stats.setdefault(stage,{}).setdefault(role,{})[kind]=summarize(rows)
    require(stats and len(output_rows)>0,"no measurements")
    if frozen and opts['probes']:
        require(len(probes)==3*n,"probe count")
    result=dict(id=name,exe=plan["exe_sha256"],schema="faceship.p66.timing.v1",
                calibration=clock_info,stages=stats,window=window,primary_coverage_us=summarize(gaps),
                hashes=hashes,pace_mode=plan["env"].get("SB4_P66_PACE","off"))
    return result,output_rows


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids",nargs="+")
    parser.add_argument("--start",type=int,default=4500)
    parser.add_argument("--seconds",type=int,default=40)
    args=parser.parse_args()
    for name in args.ids:
        result,rows=evaluate(name,args.start,args.seconds)
        folder=RUNS/name
        dst=folder/"diagnostics.json"
        if dst.exists():
            require(read(dst)==json.loads(json.dumps(result)), "changed timing result")
        else:
            names=sorted(set().union(*(r.keys() for r in rows)))
            with (folder/"timing.csv").open("x",encoding="utf-8",newline="") as file:
                writer=csv.DictWriter(file,fieldnames=names)
                writer.writeheader()
                writer.writerows(rows)
            with dst.open("x",encoding="utf-8") as file:
                json.dump(result,file,indent=2,allow_nan=False)
        for key,d in result['stages'].items():
            m=d["primary"]["gpu"]
            print(name,key,"samples",m["total"]["n"],{k:m[k]["p50"] for k in
                ("direct","layer","bounce_join","denoise","probe") if k in m})


if __name__=="__main__":
    main()
