"""CPU-only evidence for the unchanged DMA boundaries and global bounce grid."""
from pathlib import Path
import unittest

import direct
import direct_compact
import secondary


class SecondaryTests(unittest.TestCase):
    def test_grid(self):
        for lo,hi in [(0,1),(4,6),(17,20),(0,217),(837,2160),(1188,2160),(1,65535)]:
            for packets in (1,min(4,hi-lo)):
                for target in (1,2,4,8,16,32):
                    count=0
                    for j in range(packets):
                        a=lo+j*(hi-lo)//packets
                        b=lo+(j+1)*(hi-lo)//packets
                        groups=(b-a+7)//8
                        n=min(groups,(target+packets-1)//packets)
                        bounds=[min(a+8*(i*groups//n),b) for i in range(n+1)]
                        padded=[y for start,end in zip(bounds,bounds[1:]) for y in range(start,end,8)]
                        self.assertEqual(padded,list(range(a,b,8)))
                        self.assertEqual([x for x in bounds if a<=x<=b],bounds)
                        self.assertEqual(len(set(bounds)),n+1)
                        count+=n
                    self.assertLessEqual(count,max(target,packets))
                    if target<=packets:
                        self.assertEqual(count,packets)

    def test_dispatch_only(self):
        base=Path(__file__).resolve().parents[2]/"build/p66/src/crates/render/src/trace.rs"
        if not base.exists():
            self.skipTest("local P6.6 source archive needed")
        original=direct_compact.instrument(direct.instrument(base.read_text(encoding="utf-8")))
        # The P6.7 instrumentation pass batches the P3 emitter before this patch.
        original=original.replace('eprintln!("[p3-dispatch]', 'crate::p66_emit!("[p3-dispatch]')
        out=secondary.instrument(original)
        # All original audit, timing and transport statements stay byte-identical.
        first=original.index("                        if full && !p62_active {")
        end=original.index('                        crate::p66_emit!("[p3-dispatch]',first)
        self.assertIn(original[first:end],out)
        self.assertEqual(out[:original.index("                        let dispatch_band =")],
                         original[:original.index("                        let dispatch_band =")])
        self.assertEqual(out.count("d.cmd_dispatch("),original.count("d.cmd_dispatch("))
        self.assertEqual(out.count("bridge::export("),original.count("bridge::export("))
        self.assertIn("let mut p67_secondary = if p67.is_some()",out)
        with self.assertRaises(ValueError):
            secondary.instrument(out)


if __name__=="__main__":
    unittest.main()
