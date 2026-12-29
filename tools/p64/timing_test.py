"""CPU tests for live timing diagnostics, using small synthetic counter traces."""
import unittest

import timing


OPTS = dict(width=16, early=True, direct=True, rate=1, paths=4, bounces=4, fg=0,
            upscale="off", transfer="both", adaptive=True, legacy=False, flip=False)


def example():
    lines = [f"[p41-queue] worker={role} pci=g{role} calibrated=1 transfer=1 "
             "graphics_bits=64 transfer_bits=64" for role in (0,1)]
    for n in (1,2):
        serial = f"trace_frame={n} game_frame={100+n}"
        plan = f"{serial} percent=50 split_y=1 epoch=1 feedback={n-1} reset={2-n}"
        lines += [
            f"[p44-plan] {plan}",
            f"[p64-plan] {plan} source_percent={50*(n-1)} gap_us={-30*(n-1)} guard_us={25*(n-1)}",
            f"[p3-bridge] {serial} width=16 height=2 split=1 paths=4 bounces=4 reverse=0 "
            "phase=0 rate=1 resources=123 primary_f=1 worker_f=1 segments=1 bytes=384 host_wait_us=600",
            f"[p4-local] {serial} worker=1 dense=16 exports=16 enabled=1 primary=17 sparse=1",
        ]
        for role in (0,1):
            # Unrelated clock origins. Changing only the worker's absolute
            # tick values must not change the sign of primary queue overlap.
            z = role*1234567890
            end = z+125 if role else z+110
            copy = f"{z+110},{z+120}" if role else "60,70"
            tag = f"{serial} worker={role} pci=g{role} slot=1"
            lines += [
                f"[p62-work] {serial} worker={role} lo={role} hi={role+1} direct_pixels=16 "
                "transferred=16 bytes=384 audit=0",
                f"[p3-timing] {tag} bits=64 period_ns=1000 local_us=100 tail_us={end-z-100} "
                f"tick0={z} tick1={z+100} tick2={end} audit=0",
                f"[p41-dma] {tag} family=1 mode=2 bytes=384 bits=64 period_ns=1000 "
                f"bounce_ticks={z+10},{z+100} copy_ticks={copy}",
                f"[p63-early] {tag} family=1 bytes=384 direct_ticks={z+12},{z+30}",
            ]
    return "\n".join(lines + ["[p2-mirror] complete draws=2 traces=2"])


class TimingTests(unittest.TestCase):
    def test_signed_gap(self):
        self.assertEqual(timing.difference(4,2**36-3,36,1000),7)
        self.assertEqual(timing.difference(2**36-3,4,36,1000),-7)
        self.assertEqual(timing.difference(2**64-5,2**64-4,64,1),-.001)

    def test_live(self):
        result = timing.verify(example(),OPTS)
        self.assertEqual(result["feedback"],1)
        self.assertEqual(result["overall"]["gap_us"]["median"],-30)
        self.assertEqual(result["overall"]["primary_span_us"]["median"],110)
        self.assertEqual(result["overall"]["worker_span_us"]["median"],125)
        self.assertEqual(result["overall"]["bytes"],768)

    def test_bad_evidence(self):
        for old,new in (("guard_us=25","guard_us=0"), ("gap_us=-30","gap_us=30"),
                        ("bytes=384","bytes=380"), ("source_percent=50","source_percent=48"),
                        ("traces=2","traces=3"), ("calibrated=1","calibrated=0"),
                        ("copy_ticks=60,70","copy_ticks=60,1100")):
            with self.subTest(field=old), self.assertRaises(ValueError):
                timing.verify(example().replace(old,new,1),OPTS)

    def test_route_comparison(self):
        rows = timing.samples(example(),OPTS)
        current = [dict(r,draws=10,gpu_us=123) for r in rows]
        old = [dict(r,draws=10,gpu_us=150) for r in rows]
        old[1]["resources"] += 1
        comparison = timing.compare(current,old)
        self.assertEqual(comparison["matched_game_frames"]["n"],2)
        self.assertEqual(comparison["same_resources_and_draws"]["n"],1)
        self.assertEqual(comparison["same_resources_and_draws"]["gpu_saved_us"]["median"],27)


if __name__ == "__main__":
    unittest.main()
