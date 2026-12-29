"""Recheck one dual-GPU draw at a time, keeping only live slots and feedback."""
import importlib.util
from pathlib import Path


def load(name):
    path = Path(__file__).resolve().parents[1] / "p64" / (name + ".py")
    spec = importlib.util.spec_from_file_location("_p65_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


p64, timing = load("check"), load("timing")
require, match = p64.require, p64.match
fields = timing.fields
PAIRED = ("p3-dispatch", "p62-work", "p3-timing", "p41-dma", "p63-early")
TAGS = set(PAIRED) | {"p44-plan", "p64-plan", "p4-local", "p62-transfer", "p3-bridge", "p3-segment"}


class Scheduler:
    """Replay only samples retired before the current decision."""
    def __init__(self, opts):
        self.opts = opts
        self.base = opts["split"]
        self.epoch = self.last_height = self.moved = self.consumed = 0
        self.ready = {}

    def expected(self, n, row):
        require(row["reset"] in (0, 1) and 2 <= row["height"] <= 2502, "invalid height or reset")
        resized = self.last_height != row["height"]
        self.last_height = row["height"]
        if row["reset"]:
            self.ready.clear()
            self.epoch += 1
            self.filtered = self.percent = self.base
            self.streak = self.direction = 0
            self.moved = n
        require(self.epoch > 0 and (not resized or row["reset"]), "missing size reset")
        self.ready = {t: v for t, v in self.ready.items() if t >= max(n-12, self.moved)}
        target = max(self.ready, default=0)
        prior = self.percent
        source = 0
        primary = worker = tail = gap = guard = error = 0.
        if target:
            self.consumed = target
            source, (primary, worker, tail, gap, guard, error) = self.ready[target]
            require(source == prior, f"obsolete feedback at {n}")
            self.ready.clear()
            error = -error if self.opts["flip"] else error
            self.filtered, self.percent, self.streak, self.direction = p64.step(
                self.base, self.filtered, prior, error, self.streak, self.direction, n-self.moved)
            if self.percent != prior:
                self.moved = n
        match(row, feedback=target, epoch=self.epoch, percent=self.percent, width=3840,
              paths=4, bounces=4, rate=1, mode=2, base=self.base, flip=int(self.opts["flip"]))
        p64.close(row, primary_us=primary, worker_us=worker, tail_us=tail, filtered=self.filtered)
        return resized, dict(source_percent=source, step=self.percent-prior), dict(
            gap_us=gap, guard_us=guard, error_pp=error, filtered=self.filtered)


class TraceVerifier:
    def __init__(self, opts, queues, callback):
        self.opts, self.queues, self.callback = opts, queues, callback
        self.policy = Scheduler(opts)
        self.devices = p64.p63.audit.DEVICES[::-1] if opts["reverse"] else p64.p63.audit.DEVICES
        self.started = self.complete = self.submitted = 0
        self.slots = {}
        self.live = {}

    def push(self, tag, r, pos, draw):
        n = r["trace_frame"]
        if tag == "p44-plan":
            require(n == self.started+1 and self.started == self.submitted, f"trace sequence at {n}")
            require(len(self.live) < 16, f"unretired trace {min(self.live, default=0)}")
            self.started = n
            self.live[n] = dict(expected=self.policy.expected(n, r))
        require(n in self.live, f"orphan [{tag}] trace {n}")
        frame = self.live[n]
        if tag in PAIRED:
            require(r["worker"] in (0, 1), f"bad device role at {n}")
            key = tag + str(r["worker"])
        elif tag == "p3-segment":
            require(0 <= r["index"] < 4, "bad segment")
            key = tag + str(r["index"])
        else:
            key = tag
        require(key not in frame, f"duplicate [{key}] trace {n}")
        r["position"] = pos
        frame[key] = r
        if tag == "p3-bridge":
            require(draw is not None and not draw["trace"] and draw["game"] == r["game_frame"],
                    f"trace {n} has no matching raster")
            draw["trace"] = n
            frame["draw"] = draw
        if key == "p3-dispatch0":
            require(self.submitted+1 == n, "primary submission order")
            self.submitted = n
            self.check_submit(n, frame)
            frame["retired"] = 0
        if tag in ("p3-timing", "p63-early", "p41-dma"):
            require("retired" in frame, f"premature timestamp at {n}")
            frame["retired"] += 1
            if frame["retired"] == 6:
                self.retire(n, frame)
                del self.live[n]
                self.complete += 1

    def check_submit(self, n, f):
        b, plan, info = f["p3-bridge"], f["p44-plan"], f["p64-plan"]
        g, h, cut = b["game_frame"], b["height"], b["split"]
        resized, ints, costs = f["expected"]
        require(info["cut"] in (0,1) and bool(plan["reset"]) == (resized or info["cut"] == 1),
                f"camera reset mismatch {n}")
        match(info, game_frame=g, resources=b["resources"], split_y=cut, audit=0, **ints,
              **{k:plan[k] for k in ("feedback", "epoch", "percent", "reset")})
        p64.close(info, **costs)
        match(plan, game_frame=g, height=h, split_y=cut)
        require(plan["position"] < info["position"] and f["p3-dispatch1"]["position"] <
                b["position"] < f["p3-dispatch0"]["position"], f"dispatch order {n}")
        table = {k:{n:f[k]} for k in ("p3-bridge","p4-local")}
        for tag in ("p3-dispatch", "p62-work"):
            table[tag] = {(n,w):f[tag+str(w)] for w in (0,1)}
        p64.ownership(table, self.opts, n, plan["percent"], info["position"])
        lo, hi = (0,cut) if b["reverse"] else (cut,h)
        area = 3840 * (hi-lo)
        match(b, width=3840, slot=(n-1)%3, paths=4, rate=1, phase=0, bounces=4,
              segments=4, bytes=24*area)
        match(f["p62-transfer"], game_frame=g, slot=b["slot"], worker_f=b["worker_f"],
              primary_f=b["primary_f"], lo=lo, hi=hi, width=3840, height=h, segments=4,
              planes=3, direct_bytes=8*area, bounce_bytes=16*area, bytes=24*area)
        match(f["p4-local"], enabled=1, dense=area, exports=area, direct_stores=area,
              width=3840, rows=h, bytes=24*area, rate=1, layer=0, pci=self.devices[1][0])
        for i in range(4):
            part = f["p3-segment"+str(i)]
            match(part, game_frame=g, slot=b["worker_f"], lo=lo+(hi-lo)*i//4, hi=lo+(hi-lo)*(i+1)//4)
            require(part["position"] < f["p3-dispatch1"]["position"], "late segment")
        for role, slot in enumerate((b["primary_f"], b["worker_f"])):
            require(0 <= slot < 3 and (role,slot) not in self.slots, f"premature slot reuse {n}")
            self.slots[role,slot] = n
            match(f["p3-dispatch"+str(role)], pci=self.devices[role][0], slot=slot, paths=4,
                  bounces=4, phase=0, rate=1, dispatches=4 if role else 1, full=0, flip=b["reverse"])
        require(min(b[k] for k in ("ready_wait_us","consume_wait_us","host_wait_us")) >= 0
                and abs(b["host_wait_us"]-b["ready_wait_us"]-b["consume_wait_us"]) <= .002
                and b["merge_submit_us"]+.001 >= b["ready_wait_us"], f"invalid waits {n}")

    def retire(self, n, f):
        b, draw = f["p3-bridge"], f["draw"]
        data = {tag:{(n,w):f[tag+str(w)] for w in (0,1)} for tag in ("p3-timing","p41-dma","p63-early")}
        metrics = {}
        for role, prefix in enumerate(("primary", "worker")):
            q = self.queues[role]
            ticks = data["p3-timing"][n,role]
            match(ticks, audit=0)
            dma = p64.p63.sample(data["p41-dma"][n,role], data["p63-early"][n,role],
                                 ticks,b,q,role,2)
            spans = timing.endpoint(f,q,role)
            require(self.slots.pop((role,ticks["slot"])) == n, "wrong slot retired")
            for name in ("local","tail","span","gap","join"):
                metrics[prefix+"_"+name+"_us"] = spans[name]
            for name in ("bounce_us","total_copy_us","total_overlap_us","direct_us"):
                metrics[prefix+"_"+name] = dma[name]
            if not role:
                # Only compare the primary graphics clock with that same GPU's
                # end-of-frame timestamp. Host presentation uses a different clock.
                post = draw["gpu_end_us"] - ticks["tick2"]*ticks["period_ns"]//1000
                pre = draw["gpu_us"] - spans["span"] - post
                require(min(pre,post) >= -2, f"join outside GPU frame at trace {n}")
                metrics.update(primary_pre_us=pre,primary_post_us=post,trace_gpu_us=draw["gpu_us"])
        feedback = p64.feedback(data,n,True,True)
        if feedback and n >= self.policy.moved and n > self.policy.consumed:
            self.policy.ready[n] = (f["p44-plan"]["percent"],feedback)
        for key in ("host_wait_us","consume_wait_us","ready_wait_us","merge_submit_us"):
            metrics[key] = b[key]
        self.callback(f,metrics)

    def finish(self):
        require(not self.live and not self.slots and self.complete == self.started >= 4,
                "incomplete dual queue drain or no host ring wrap")
