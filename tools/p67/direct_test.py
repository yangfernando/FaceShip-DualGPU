"""CPU checks for P6.7 ownership, compact probe addressing and the audit path."""
import importlib.util
from pathlib import Path
import shutil
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]/"build/p66/src"


def load(name):
    spec = importlib.util.spec_from_file_location("p67_"+name,HERE/(name+".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


direct = load("direct")
compact = load("direct_compact")


def positions(w,h,lo,hi,segments):
    """Model the two launches and their return guards on padded grids."""
    groups = (h+7)//8
    n = min(groups,segments)
    for i in range(n):
        begin, end = 8*(i*groups//n),8*((i+1)*groups//n)
        for y in range(begin,end):
            for x in range(8*((w+7)//8)):
                if y>=h or x>=w or (lo<=y<hi and x%8==3 and y%8==3):
                    continue
                yield x,y
    first = (lo+4)//8
    lines = (hi+4)//8-first
    for lane_y in range(8*((lines+7)//8)):
        for lane_x in range(8*(((w+4)//8+7)//8)):
            x,y = 8*lane_x+3,8*(lane_y+first)+3
            if x<w and lo<=y<hi:
                yield x,y


class DirectTests(unittest.TestCase):
    def test_exact_ownership(self):
        for w,h in ((1,2),(3,7),(4,8),(8,9),(11,12),(12,17),(17,63),(18,129),(68,135)):
            for cut in {1,h-1,h//2,max(1,h//3)}:
                for lo,hi in ((0,cut),(cut,h)):
                    for n in (1,2,4,8,16):
                        with self.subTest(w=w,h=h,lo=lo,hi=hi,n=n):
                            visited = list(positions(w,h,lo,hi,n))
                            self.assertEqual(len(visited),w*h)
                            self.assertEqual(set(visited),{(x,y) for x in range(w) for y in range(h)})

    def test_large_boundaries(self):
        for rows in (719,1081,2160,2502,65535):
            coords = list(range(3,rows,8))
            for pct in (1,2,47,54,55,62,99):
                cut = rows*pct//100
                for lo,hi in ((0,cut),(cut,rows)):
                    self.assertEqual([y for y in coords if lo<=y<hi],
                                     [i*8+3 for i in range((lo+4)//8,(hi+4)//8)])

    @unittest.skipUnless((BASE/"crates/render/src/trace.rs").is_file(),"P6.6 source archive needed")
    def test_native_reference_unchanged(self):
        with tempfile.TemporaryDirectory() as loc:
            tree = Path(loc)
            for name in ("crates/render/src/trace.rs","crates/render/src/renderer.rs",
                         "tools/shaders/src/main.rs","crates/render/shaders/pathtrace.wgsl"):
                (tree/name).parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(BASE/name,tree/name)
            render = tree/"crates/render"
            target = render/"src/trace.rs"
            original = target.read_text(encoding="utf-8")
            anchor = "                if n == 0 && p62_active {"
            end = original.index("                    if !p3_worker {\n                        d.cmd_bind_pipeline",
                                 original.index(anchor))
            reference = original[original.index(anchor):end]
            wgsl = render/"shaders/pathtrace.wgsl"
            raw = wgsl.read_bytes()
            direct.patch(tree)
            self.assertIn(reference,target.read_text(encoding="utf-8"))
            compact.patch(tree)
            source = target.read_text(encoding="utf-8")
            self.assertIn(reference,source)
            self.assertEqual(raw,wgsl.read_bytes())
            native = wgsl.read_text(encoding="utf-8")
            variant = (render/"shaders/direct_compact.wgsl").read_text(encoding="utf-8")
            start = "    let p62_count = (trace.paths & 512u) != 0u;"
            self.assertEqual(native[native.index(start):],variant[variant.index(start):])
            self.assertIn("if p62_active && crate::renderer::p67_requested()",source)
            self.assertEqual(source.count("d.cmd_dispatch_base("),1)
            with self.assertRaises(ValueError):
                compact.patch(tree)


if __name__=="__main__":
    unittest.main()
