"""CPU-only tests for P4.1 launch options, stage boundaries and DMA timestamp checks."""

import importlib.util
from pathlib import Path
import unittest


spec = importlib.util.spec_from_file_location("_p41_fixed_perf", Path(__file__).with_name("perf.py"))
perf = importlib.util.module_from_spec(spec)
spec.loader.exec_module(perf)
bench = perf.bench


def boundaries(a):
    names = bench.order(a)
    count = a.warmup + 3*a.draws
    result = [f"[p41-begin] game_frame={a.frame} stages={len(names)}"]
    for i,name in enumerate(names):
        dual = name in bench.MODES
        mode = bench.MODES.index(name) if dual else 0
        kind = 2 if dual else int(name == "split")
        offset = 600 + i*count
        budget = f"index={i} mode={mode} dual={int(dual)} split={0 if name=='full' else a.split} first_row={offset}"
        stage = f"mode={kind} game_frame={a.frame} first_row={offset}"
        result.extend([f"[p41-stage] {budget}", f"[p4-stage] {stage}",
                       f"[p4-stage-end] {stage} draws={count}",
                       f"[p41-stage-end] {budget} draws={count}"])
    result.append(f"[p41-complete] game_frame={a.frame} stages={len(names)}")
    return result


def dma(**changes):
    # Two sequential worker bands with the second bounce overlapping the first transfer.
    sample = dict(worker=1, mode=2, family=1, segments=2, period_ns=1000.0, bits=36,
                  bounce_ticks=[10, 30, 30, 50], copy_ticks=[30, 40, 50, 60],
                  bounce_us=40, copy_us=20, overlap_us=10)
    return {**sample, **changes}


class Bench(unittest.TestCase):
    def test_isolated_launch_recipe(self):
        args = bench.parse("cpu --route title --frame 600 --modes both primary serial --full --audit".split())
        self.assertEqual(bench.order(args), ["both", "primary", "serial", "split", "full"])
        config,cmd,env,stage = bench.recipe(args, bench.RUNS/"cpu")
        self.assertEqual(Path(cmd[0]), bench.build.EXE)
        self.assertEqual(Path(cmd[cmd.index("--nand")+1]), bench.RUNS/"cpu/nand")
        self.assertNotIn("--timeout", cmd)
        self.assertIn("frame_interpolation = false",config)
        self.assertEqual(env["SB4_P41_MODES"], "both,primary,serial")
        self.assertEqual(env["SB4_P41_MODE"], "both")
        self.assertEqual(env["SB4_P41_BENCH"], "1")
        self.assertEqual(env["SB4_P41_FULL"], "1")
        self.assertEqual(env["SB4_P4_AUDIT"], "1")
        self.assertNotIn("SB4_P4_SUITE",env)
        self.assertIsNone(stage)
        self.assertEqual(bench.order(bench.parse(["cpu"])), ["serial","primary","both","split"])
        for invalid in ("cpu --modes primary primary","cpu --split 0","cpu --frame 200","../bad","cpu --draws 0"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                bench.parse(invalid.split())

    def test_markers_and_global_offsets(self):
        args = bench.parse("cpu --modes both serial --warmup 1 --draws 3 --full".split())
        lines = boundaries(args)
        stages = perf.markers(lines,args)
        self.assertEqual([s[3] for s in stages],[600,610,620,630])
        for broken in (lines[:-1], lines+[lines[-1]], lines[:1]+lines[2:],
                       lines[:5]+["[p41-dma] invalid"]+lines[5:],
                       lines+["[p3-segment] invalid"],
                       [s.replace("first_row=620","first_row=621") for s in lines],
                       [s.replace("dual=1","dual=0") for s in lines],
                       [s.replace("split=62","split=65") for s in lines]):
            with self.assertRaises(ValueError):
                perf.markers(broken,args)

    def test_clock_wrap_and_early_primary_import(self):
        wrap = 1 << 36
        row = dma(worker=0,mode=1,bounce_ticks=[wrap-10,30],
                  copy_ticks=[wrap-15,wrap-5,25,35])
        self.assertEqual(perf.dma_values(row)["overlap_us"],10)
        self.assertEqual(perf.dma_values(dma())["copy_us"],20)

    def test_reject_invalid_dma(self):
        for fields in [dict(overlap_us=12),dict(copy_us=21),dict(bounce_us=500),dict(bits=0),
                       dict(bounce_ticks=[10,30]),dict(copy_ticks=[29,39,50,60]),
                       dict(copy_ticks=[30,51,50,60]),dict(period_ns=float("nan")),dict(family=0)]:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                perf.dma_values(dma(**fields))

    def test_dma_event_matches_the_exact_submission(self):
        devices = {1:dict(graphics_bits=64, transfer_bits=36)}
        trace = {(1,1):dict(slot=2, trace_frame=89, game_frame=4000, pci="03:00.0")}
        gpu = {(1,1):dict(period_ns=1000)}
        bands = [dict(segments=2, bytes=8192)]
        row = dma(slot=2, trace_frame=89, game_frame=4000, pci="03:00.0", bytes=8192)

        def line(record):
            def value(v):
                return ",".join(map(str,v)) if isinstance(v,list) else str(v)
            return "[p41-dma] " + " ".join(f"{k}={value(v)}" for k,v in record.items())

        def check(lines):
            return perf.dma_samples(lines,devices,2,trace,gpu,bands)

        self.assertEqual(check([line(row)])[1,1]["overlap_us"],10)
        for key,bad in dict(mode=1,family=0,bytes=4096,slot=1,trace_frame=88,game_frame=3999,
                            bits=64,pci="01:00.0",period_ns=1,worker=0).items():
            with self.subTest(key=key), self.assertRaises(ValueError):
                check([line({**row,key:bad})])
        for lines in ([], [line(row),line(row)]):
            with self.assertRaises(ValueError):
                check(lines)

    def test_full_scope_device_pair(self):
        lines = []
        for role, pci in enumerate(("01:00.0","03:00.0")):
            lines.append(f"[p41-queue] worker={role} pci={pci} requested=2 graphics=0 transfer=1 "
                         "graphics_bits=64 transfer_bits=64 flags=12 granularity=1,1,1 calibrated=1 queue_index=0")
            for name in ("around","specular"):
                lines.append(f"[p41-image] worker={role} pci={pci} name={name} width=1280 height=720 "
                             "graphics=0 transfer=1 sharing=concurrent format=rgba16f layout=general")
        self.assertEqual(len(perf.check_queues(lines)[1]),4)
        for broken in [lines[:-1],lines+[lines[0]],[x.replace("flags=12","flags=7") for x in lines],
                       [x.replace("transfer=1","transfer=0") for x in lines]]:
            with self.assertRaises(ValueError):
                perf.check_queues(broken)


if __name__ == "__main__":
    unittest.main()
