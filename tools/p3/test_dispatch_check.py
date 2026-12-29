"""Synthetic P3 log tests. No Vulkan, no game input, and no files written."""
import unittest

from dispatch_check import verify


def fixture(flip=False, reverse=False):
    settings = dict(width=1280, rate=2, split=62, flip=flip, reverse=reverse, paths=4, frames=[101])
    lines, tail = [], []
    cards = ["01:00.0", "03:00.0"]
    if reverse:
        cards.reverse()
    # 9 output rows, cut at row 5. Independent queue slots deliberately differ.
    master, worker = ((5, 9), (0, 5)) if flip else ((0, 5), (5, 9))
    for n, game in enumerate([100, 101, 101, 102], 1):
        serial = f"trace_frame={n} game_frame={game}"
        slots = [n % 2, (n + 1) % 2]
        audit = int(game == 101)
        budget = f"rate=2 paths=4 bounces=4 phase={(0,3,1,2)[n % 4]}"
        height = worker[1] - worker[0]
        for i in range(4):
            lo, hi = worker[0]+i*height//4, worker[0]+(i+1)*height//4
            lines.append(f"[p3-segment] {serial} slot={slots[1]} index={i} lo={lo} hi={hi}")
        for role in (1, 0):
            device = f"worker={role} pci={cards[role]} slot={slots[role]} audit={audit}"
            if not role:
                consume = int(n > 3)
                lines.append(f"[p3-bridge] {serial} slot={(n-1)%3} worker_f={slots[1]} primary_f={slots[0]} "
                             f"width=640 height=9 split=5 reverse={int(flip)} segments=4 bytes={640*height*16} "
                             f"ready_wait_us=17.001 consume_wait_us={consume} merge_submit_us=25.2 "
                             f"host_wait_us={17+consume}.001 resources=9100 {budget}")
            lines.append(f"[p3-dispatch] {serial} {device} trace_width=640 trace_height=9 split_y=5 "
                         f"master_lo={master[0]} master_hi={master[1]} worker_lo={worker[0]} worker_hi={worker[1]} "
                         f"{budget} dispatches={4 if role else 1} full={0 if role else audit} flip={int(flip)}")
            # Query results may be emitted out of serial order. Exercise 36-bit rollover.
            origin = (1 << 36) - 1000 if n == 1 else n*10000-1000
            end = 0 if n == 1 else n*10000
            tail.append(f"[p3-timing] {serial} {device} local_us=1.0 tail_us=0.25 "
                        f"bits=36 period_ns=1 tick0={origin} tick1={end} tick2={end+250}")
    return "\n".join(lines + tail[::-1] + ["[p2-mirror] complete draws=7 traces=4"]), settings


class DispatchCheck(unittest.TestCase):
    def test_normal_flipped_and_reversed(self):
        for flip in (False, True):
            for reverse in (False, True):
                text, opts = fixture(flip, reverse)
                result, rows = verify(text, opts)
                self.assertEqual(result["traces"], 4)
                self.assertEqual(result["audited"], 2)
                self.assertEqual(result["bytes"], 4*640*(5 if flip else 4)*16)
                self.assertEqual([r["slot"] for r in rows], [0, 1, 2, 0])
                self.assertEqual([r["phase"] for r in rows], [3, 1, 2, 0])
                self.assertEqual(rows[0]["tail_us"], .25)
                self.assertEqual(result["primary_pci"], "03:00.0" if reverse else "01:00.0")

    def test_corruption(self):
        text, opts = fixture()
        for old, new in [
                ("index=1 lo=6", "index=1 lo=5"), ("index=1 lo=6", "index=1 lo=7"),
                ("trace_frame=2", "trace_frame=1"), ("worker_hi=9", "worker_hi=8"),
                ("slot=0 worker_f=", "slot=1 worker_f="), ("worker_f=0", "worker_f=1"),
                ("dispatches=4", "dispatches=5"), ("audit=1", "audit=0"), ("full=0", "full=1"),
                ("phase=3", "phase=1"), ("rate=2", "rate=1"), ("paths=4", "paths=2"),
                ("bounces=4", "bounces=3"), ("bytes=40960", "bytes=40961"),
                ("consume_wait_us=0", "consume_wait_us=1"), ("merge_submit_us=25.2", "merge_submit_us=12"),
                ("host_wait_us=17.001", "host_wait_us=NaN"), ("tick1=0 ", "tick1=5 "),
                ("period_ns=1", "period_ns=2"), ("local_us=1.0", "local_us=inf"),
                ("slot=0", "slot=0 slot=0"), ("traces=4", "traces=5"), ("pci=03:00.0", "pci=01:00.0")]:
            with self.subTest(old=old, new=new):
                self.assertIn(old, text)
                with self.assertRaises(ValueError):
                    verify(text.replace(old, new, 1), opts)

    def test_incomplete_or_extra(self):
        text, opts = fixture()
        lines = text.splitlines()
        for i in range(4, 9):
            with self.assertRaises(ValueError):
                verify("\n".join(lines[:i] + lines[i+1:]), opts)
        for extra in ("[p3-error] stale key", "[p3-inject] stale", "[p2-split-error]", lines[-2]):
            with self.assertRaises(ValueError):
                verify(text + "\n" + extra, opts)
        for override in (dict(reverse=True), dict(flip=True), dict(stale=1), dict(frames=[101, 201])):
            with self.assertRaises(ValueError):
                verify(text, opts | override)


if __name__ == "__main__":
    unittest.main()
