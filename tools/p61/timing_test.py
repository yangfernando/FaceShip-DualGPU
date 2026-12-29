"""Paired CPU timers must cover the measured work once per participating device."""
import types
import unittest

class TimingTests(unittest.TestCase):
    def setUp(self):
        import compare
        self.compare=compare
        self.args=types.SimpleNamespace(warmup=1,draws=2,frame=4200)
        self.lines=[f"[p61-{tag}] block={block} draw={draw} worker={role} game_frame=4200 ns={ns}\n"
                    for tag in ("find","commands") for block in range(4)
                    for draw in range(1 if block==0 else 2) for role in (0,1)
                    for ns in [999000 if not block else 1000*(role+1)]]
    def parse(self,lines):
        out=[{},{}]
        self.compare.host_costs("".join(lines),self.args,1,out)
        return out
    def test_skip_warmup(self):
        rows=self.parse(self.lines)
        self.assertEqual([x["find_us"] for x in rows],[1,2])
        self.assertEqual([x["commands_p95_us"] for x in rows],[1,2])
    def test_missing_duplicate_or_mixed_draw(self):
        for lines in (self.lines[:-1],self.lines+self.lines[:1],
                      [self.lines[0].replace("4200","4100")]+self.lines[1:]):
            with self.assertRaises(ValueError):
                self.parse(lines)

if __name__=="__main__":
    unittest.main()

