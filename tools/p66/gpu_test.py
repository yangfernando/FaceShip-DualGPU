"""CPU-only checks of timestamp parsing, query lifetimes and probe placement."""
import unittest

import gpu
import gpu_probe


def example(role):
    n = 9 if role else 15
    ticks = ",".join(str((i*100-300)%(1<<36)) for i in range(n))
    return (f"[p66-gpu] trace_frame=17 game_frame=4000 worker={role} pci=0{1+2*role}:00.0 slot=1 "
            f"seq=1 block=0 draw=0 bits=36 period_ns=2 marks={n} ticks={ticks} "
            f"width=3840 rows=2160 rate=1 paths=4 bounces=4 layer={1-role} denoise={1-role} audit=0")


class GPUClockTests(unittest.TestCase):
    def test_wrapped_clocks(self):
        for role in (0,1):
            row = gpu.parse(example(role))
            self.assertEqual(len(row["ticks"]),row["marks"])
            self.assertEqual(row["times_us"]["tlas"],.2)
            self.assertEqual(row["times_us"]["bounce_join"],.2)
            self.assertEqual(row["times_us"]["finish"],0 if role else .2)
            self.assertAlmostEqual(sum(row["times_us"].values()),1.6 if role else 2.8)

    def test_bad_trace(self):
        for before,after in [("marks=9","marks=15"),("period_ns=2","period_ns=nan"),
                             ("slot=1","slot=3"),("denoise=0","denoise=1"),
                             (",100,200,",",200,100,"),("worker=1","worker=1 worker=1")]:
            with self.subTest(field=before),self.assertRaises(ValueError):
                gpu.parse(example(1).replace(before,after))

    def test_worker_and_probe(self):
        file = gpu.HERE.parents[1]/"build/p64/src/crates/render/src/trace.rs"
        if not file.exists():
            self.skipTest("local P6.4 source archive needed")
        base = file.read_text(encoding="utf-8")
        clock = gpu.instrument(base)
        code = gpu_probe.instrument(clock)
        self.assertEqual(clock.count("d.cmd_dispatch("),base.count("d.cmd_dispatch("))
        self.assertEqual(code.count("d.cmd_dispatch("),clock.count("d.cmd_dispatch(")+1)
        self.assertIn("expected:if p3_worker { 9 } else { TIMER_MARKS }",clock)
        self.assertIn("if fixed.is_some() && p3_active && !gpu.p2_worker && !audit && p62_enabled()",code)
        start = code.index("if p66_probe != 0 {")
        for marker in ("if p66_probe == 2", "if p66_probe == 3", "d.cmd_reset_query_pool(cmd,pool,first,2)",
                       "d.cmd_write_timestamp2(", "d.cmd_dispatch(",
                       "d.cmd_write_timestamp2(", "memory_barrier(everything)",
                       "for offset in [0u64,16]", "d.cmd_fill_buffer(cmd,self.openness.buffer,offset,8,0)",
                       "memory_barrier(everything)", "push(self.layout,constant_bytes)",
                       "&p2_bounds(p62_lo,p62_hi)", "d.cmd_dispatch(", "mark(6);",
                       "bridge::p63_export_direct(", "let cmd = p3_cmd;", "t.mark(d, cmd, f, 8);"):
            start = code.index(marker,start)+len(marker)
        with self.assertRaises(ValueError):
            gpu_probe.instrument(code)


if __name__=="__main__":
    unittest.main()
