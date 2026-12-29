"""Install optional fast row balancing after P6.7 and before band scheduling."""
from pathlib import Path
import math

HERE = Path(__file__).resolve().parent


def transform(s):
    def once(key, value, count=1):
        nonlocal s
        if s.count(key)!=count:
            raise ValueError(f"P6.8 balance: expected {count} occurrence(s) of {key!r}")
        s = s.replace(key,value)

    once("    primary_gap: Option<f64>,","""    primary_gap: Option<f64>,
    p68_clock: [Option<(u64,u32,f64)>; 2],""")
    once("        P44Sample {\n            primary_gap:", """        P44Sample {
            p68_clock: [None,None],
            primary_gap:""",2)
    once("    filter: P64Filter,", "    filter: P64Filter,\n    balance: P68Balance,")
    once("            self.filter = P64Filter::default();","""            self.filter = P64Filter::default();
            self.balance = P68Balance::default();""")
    once("            p44_dma(self.worker, tag.key, tag.mode, bounce_us, total_copy_us, total_overlap_us, gap);",
         """            p44_dma(self.worker, tag.key, tag.mode, bounce_us, total_copy_us, total_overlap_us, gap,
                (bounce[0],self.bits,self.period));""")
    once("copy: f64, overlap: f64, gap: Option<f64>) {",
         "copy: f64, overlap: f64, gap: Option<f64>, clock:(u64,u32,f64)) {")
    once("                if !worker { sample.primary_gap = gap; }","""                if !worker { sample.primary_gap = gap; }
                sample.p68_clock[worker as usize] = Some(clock);""")
    once("        self.decision = P64Decision::default();","""        self.decision = P64Decision::default();
        self.balance.clear_log();""")
    once("""                input.step = self.filter.advance(&mut self.filtered, input, s.base,
                    frame.trace - self.last_change);""","""                input.step = if crate::renderer::p68_balance() {
                    let (_, witness) = self.pending.get(&t).ok_or("missing P6.8 feedback")?;
                    self.balance.observe(t, witness, input, s.flip);
                    self.balance.advance(&mut self.filtered, percent, s.base,
                        frame.trace-self.last_change, frame.trace-t)
                } else {
                    self.filter.advance(&mut self.filtered, input, s.base,
                        frame.trace - self.last_change)
                };""")
    once("                    u8::from(cut), u8::from(audit), d.guard_us);","""                    u8::from(cut), u8::from(audit), d.guard_us);
                if crate::renderer::p68_balance() {
                    state.balance.log(&p, d, state.filtered);
                }""")
    return s+"\n"+(HERE/"balance.rs").read_text(encoding="utf-8")


def patch(tree: Path):
    src=(tree/"crates/render/src/p3_bridge.rs").resolve()
    if not src.is_relative_to((HERE.parents[1]/"build/p68").resolve()):
        raise ValueError("P6.8 needs a private build tree")
    src.write_text(transform(src.read_text(encoding="utf-8")),encoding="utf-8",newline="\n")


def _check(row, **expected):
    for k,target in expected.items():
        if isinstance(target,float):
            valid = math.isfinite(float(row[k])) and abs(float(row[k])-target)<0.00001
        else:
            valid = str(row[k]) == str(target)
        if not valid:
            raise ValueError(f"balance trace {row.get('trace_frame')}: {k}={row[k]} expected {target}")


class Balance:
    """Offline replay. Start a fresh instance at each P64 reset."""
    def __init__(self):
        self.previous = None

    @staticmethod
    def verify_idle(info, fast):
        if "dma_bound" in fast:
            _check(fast,dma_bound=0)
        _check(fast,trace_frame=info["trace_frame"],game_frame=info["game_frame"],
               feedback=0, step=0, percent=info["percent"],filtered=float(info["filtered"]),
               p_tick=0,w_tick=0,p_bits=0,w_bits=0,p_ns=0.,w_ns=0.,
               p_us=0.,w_us=0.,p_span_us=0.,w_span_us=0.,copy_us=0.,
               p_outer_us=0.,w_outer_us=0.,credit_us=0.,drive_pp=0.)
        _check(info,feedback=0,step=0)

    def step(self,base,filtered,percent,error,streak,direction,age,info,fast,data=None):
        """P64 step signature plus parsed plan, balance row and optional raw event tables.

        age is the elapsed serial count since the last change. error is the
        original signed (flip-adjusted) P64 percentage-point pressure.
        """
        n,t = int(info["trace_frame"]),int(info["feedback"])
        if not 1<=n-t<=12 or int(fast["flip"]) not in (0,1):
            raise ValueError("invalid balance feedback")
        _check(fast, trace_frame=n,game_frame=info["game_frame"],feedback=t)
        _check(info, source_percent=percent,error_pp=float(error))
        local,spans,clocks = [],[],[]
        for role,label in enumerate(("p","w")):
            if data is not None:
                stamp=data["p3-timing"][t,role]
                dma=data["p41-dma"][t,role]
                clock=(int(dma["bounce_ticks"].split(",")[0]), int(dma["bits"]), float(dma["period_ns"]))
                cost=float(stamp["local_us"])
                span=cost+float(stamp["tail_us"])
                _check(fast, **{label+"_tick":clock[0],label+"_bits":clock[1],label+"_ns":clock[2],
                               label+"_us":cost,label+"_span_us":span})
            else:
                clock=(int(fast[label+"_tick"]),int(fast[label+"_bits"]),float(fast[label+"_ns"]))
                cost=float(fast[label+"_us"])
                span=float(fast[label+"_span_us"])
            if not (1<=clock[1]<=64 and 0<=clock[0]<1<<clock[1] and 0<clock[2]<=1e6 and 0<cost<=span<200000):
                raise ValueError("invalid balance sample")
            local.append(cost)
            spans.append(span)
            clocks.append(clock)
        copy=float(fast["copy_us"])
        if data is not None:
            early=data.get("p63-early",{}).get((t,0))
            copy=float(early["total_copy_us"] if early else data["p41-dma"][t,0]["copy_us"])
            _check(fast,copy_us=copy)
        if not 0<copy<100000:
            raise ValueError("invalid balance DMA duration")
        outer=[0.,0.]
        old=self.previous
        if old is not None and old[0]+1==t:
            for i,(current,bits,ns) in enumerate(clocks):
                prior=old[1][i]
                half=1<<(bits-1)
                delta=((current-prior[0]+half)%(half*2)-half)*ns/1000.
                value=delta-old[2][i]
                if prior[1:]!=(bits,ns) or not -50<=value<50000 or delta>=50000:
                    outer=[0.,0.]
                    break
                outer[i]=max(0.,value)
        self.previous=(t,clocks,spans)
        p,w=local
        guard=max(0.,spans[1]-p)
        gap=float(info["gap_us"])
        sign=-1. if int(fast["flip"]) else 1.
        clamp=lambda x:max(-4., min(4.,x))
        _check(info,guard_us=guard,error_pp=clamp(sign*50.*(max(gap,0.)+min(gap+guard,0.))/(p+w)))
        credit=min(max(0.,outer[0]-outer[1]),.18*p,.28*copy)*max(0.,min(1.,1.-guard/(.45*p)))
        drive=clamp(sign*50.*(max(gap,0.)+min(gap+max(0.,guard-credit),0.))/(p+w))
        # Older P68 recordings predate the continuous-DMA estimator.
        if "dma_bound" in fast:
            slack=p+gap-copy
            bound=(copy>=.75*p and -.005*copy<=slack<=.05*copy and spans[1]<1.6*p
                   and outer[0]>.55*p and outer[1]>.2*w)
            _check(fast,dma_bound=int(bound))
            if bound:
                drive=clamp(sign*90.*(gap-copy/32.)/(p+w))
        _check(fast,p_outer_us=outer[0],w_outer_us=outer[1],credit_us=credit,drive_pp=drive)
        prior=percent
        if n-t>6:
            self.previous=None
            streak,filtered=0,float(percent)
        else:
            lo,hi=min(base,20),max(base,80)
            filtered+=.55*(max(lo,min(hi,percent+drive))-filtered)
            side=1 if drive>=1.15 else -1 if drive<=-1.15 else 0
            streak=max(-4,min(4,streak+side)) if streak*side>0 else side
            reverse=side*direction<0
            distance=(filtered-percent)*side
            ready=(age>=8 and abs(streak)>=3 and distance>=(3.15 if age<32 else 1.8)) if reverse else (
                age>=4 and abs(streak)>=2 and distance>=1.1)
            if ready:
                percent=max(lo,min(hi,percent+side*(1 if reverse or distance<2.8 else 2)))
                direction,streak,filtered=side,0,float(percent)
                self.previous=None
        _check(fast,step=percent-prior,percent=percent,filtered=float(filtered),direction=direction,streak=streak)
        _check(info,step=percent-prior,percent=percent,filtered=float(filtered))
        return filtered,percent,streak,direction
