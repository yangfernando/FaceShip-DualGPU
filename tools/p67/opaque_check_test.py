"""Synthetic log and local read-only provenance checks. Never launches a game."""
import importlib.util
from pathlib import Path
import struct
import unittest

spec = importlib.util.spec_from_file_location("_p67_check_opaque",Path(__file__).with_name("opaque_check.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def fixture(active=True, audit=True, flip=False):
    p,w = ((40,80),(0,40)) if flip else ((0,40),(40,80))
    opts = dict(opaque=active,direct=True,secondary=8,width=16,frames=[120] if audit else [],
                flip=flip,early=True)
    lines = []
    def line(tag,**kw):
        lines.append(f"[{tag}] trace_frame=1 game_frame=120 "+" ".join(f"{k}={v}" for k,v in kw.items()))
    for i,(lo,hi) in enumerate(c.sub.packets(*w,4)):
        line("p3-segment",slot=1,index=i,lo=lo,hi=hi)
    payload = dict(bytes=15360,segments=4)
    amounts = dict(lo=w[0],hi=w[1],direct_bytes=5120,bounce_bytes=10240,**payload)
    cards = ["01:00.0","03:00.0"]
    for role,span,count in ((1,w,4),(0,p,1)):
        if not role:
            line("p62-transfer",slot=0,primary_f=0,worker_f=1,width=16,height=80,planes=3,**amounts)
            line("p3-bridge",slot=0,primary_f=0,worker_f=1,width=16,height=80,rate=1,phase=0,
                 split=40,reverse=int(flip),**payload)
        line("p67-secondary",worker=role,slot=role,**c.sub.geometry(*span,count,8))
        line("p67-opaque",worker=role,slot=role,enabled=int(active),audit=int(audit),
             reference=int(audit and role==0))
        line("p3-dispatch",worker=role,pci=cards[role],slot=role,trace_width=16,trace_height=80,split_y=40,
             master_lo=p[0],master_hi=p[1],worker_lo=w[0],worker_hi=w[1],dispatches=count,
             rate=1,phase=0,flip=int(flip),audit=int(audit),full=int(audit and not role))
    for role in (0,1):
        tag = dict(worker=role,pci=cards[role],slot=role)
        line("p63-early",**tag,**amounts)
        line("p41-dma",**tag,**payload,bounce_ticks="1,2,3,4,5,6,7,8" if role else "1,8",
             copy_ticks="2,3,4,5,6,7,8,9")
    return lines,opts


class OpaqueValidation(unittest.TestCase):
    def test_equal_audit_selection_for_both_roles(self):
        for active in (False,True):
            for audit in (False,True):
                for flip in (False,True):
                    result = c.verify(*fixture(active,audit,flip))
                    self.assertEqual(result["references"],int(audit))
                    self.assertEqual(result["primary"]["selected"],int(active))
                    self.assertEqual(result["worker"]["selected"],int(active))
                    self.assertEqual((result["bytes"],result["dma_segments"]),(15360,4))

    def test_disabled_fallback(self):
        self.assertFalse(c.verify([],dict(opaque=False,direct=False))["enabled"])
        with self.assertRaises(ValueError):
            c.verify(fixture()[0],dict(opaque=False,direct=False))
        with self.assertRaises(ValueError):
            c.verify([],dict(opaque=True,direct=False))

    def test_rejects_mixed_mode_stale_reference_or_changed_payload(self):
        rows,opts = fixture()
        for k,r in enumerate(rows):
            if not r.startswith(("[p67-opaque]","[p63-early]","[p41-dma]")):
                continue
            for wrong in (rows[:k]+rows[k+1:],rows[:k]+[r]+rows[k:]):
                with self.assertRaises(ValueError):
                    c.verify(wrong,opts)
        text = "\n".join(rows)
        for old,new in (("enabled=1","enabled=0"), ("reference=0","reference=1"),
                        ("reference=1","reference=0"),("full=1","full=0"),
                        ("audit=1","audit=0"),("bytes=15360","bytes=15359"),
                        ("primary_f=0","primary_f=1"),("direct_bytes=5120","direct_bytes=5119"),
                        ("segments=4","segments=5"),("bounce_ticks=1,8","bounce_ticks=1,2,3,8")):
            self.assertIn(old,text)
            with self.subTest(field=old),self.assertRaises(ValueError):
                c.verify(text.replace(old,new,1),opts)

    def test_spirv_requires_actual_compute_entry(self):
        header=struct.pack("<5I",0x07230203,0x10300,0,50,0)
        name=b"cs_bounce\x00\x00\x00"
        entry=struct.pack("<HHII",15,6,5,1)+name
        self.assertEqual(c.compute_entries(header+entry),["cs_bounce"])
        for bad in (header,header+entry[:-4],header+entry*2,header+bytes(4),
                    header+struct.pack("<HHII",15,6,4,1)+name):
            with self.assertRaises(ValueError):
                c.compute_entries(bad)

    def test_original_and_generated_shaders(self):
        shaders = c.ROOT/"build/p64/src/crates/render/shaders"
        if not (shaders/"pathtrace.wgsl").is_file():
            self.skipTest("local generated P6.4 reference not installed")
        original = (shaders/"pathtrace.wgsl").read_text(encoding="utf-8")
        aux = c.load("opaque").shader(original)
        c.check_source(original,aux)
        with self.assertRaises(ValueError):
            c.check_source(original,aux.replace("fn cs_bounce(","fn other("))
        with self.assertRaises(ValueError):
            c.check_source(original,original)

    def test_original_reference_bound_before_alternative(self):
        src = c.ROOT/"build/p67/src/crates/render/src/trace.rs"
        ref = c.ROOT/"build/p64/src/crates/render/src/trace.rs"
        if not src.is_file() or not ref.is_file():
            self.skipTest("local diagnostic source not installed")
        source = src.read_text(encoding="utf-8")
        if "P67_OPAQUE" not in source:
            source = c.load("opaque").instrument(source)
        base = ref.read_text(encoding="utf-8")
        self.assertEqual(len(c.routing(base,source)),64)
        for a,b in (("COMPUTE,bounce);","COMPUTE,physical_pipeline);"),
                    ("COMPUTE, physical_pipeline);","COMPUTE, pipeline);"),
                    ("p67.is_some() && crate::renderer::p67_opaque()","true")):
            with self.subTest(field=a),self.assertRaises(ValueError):
                c.routing(base,source.replace(a,b))


if __name__=="__main__":
    unittest.main()
