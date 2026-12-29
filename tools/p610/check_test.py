"""CPU-only tests for packet accounting, bit preservation and accepted clocks."""
import hashlib
import importlib.util
from pathlib import Path
import struct
import sys
import tempfile
import unittest

before = {k:sys.modules.get(k) for k in ("build","check","subcheck","stability_trace","balance","run")}
paths = sys.path.copy()
spec = importlib.util.spec_from_file_location("_p610_checks",Path(__file__).with_name("check.py"))
c = importlib.util.module_from_spec(spec)
spec.loader.exec_module(c)


def fixture(n=17,flip=False,enabled=True,dense=False,hybrid=False):
    rows = []
    w,h,split = 11,21,8
    lo,hi = (0,split) if flip else (split,h)
    if enabled:
        for i in range(4):
            x=lo+(hi-lo)*i//4
            y=lo+(hi-lo)*(i+1)//4
            area=w*(y-x)
            retained = 2*area if dense else (area if hybrid else 0)+i
            header = 8+16*((area+31)//32)
            rows.append(f"[p610-wire] trace_frame={n} game_frame=4200 band={i} lo={x} hi={y} "
                        f"width={w} count={retained} raw={16*area} bytes={header+8*retained}")
    rows.append(f"[p3-bridge] trace_frame={n} game_frame=4200 width={w} height={h} split={split} "
                f"reverse={int(flip)} segments=4 bytes={w*(hi-lo)*24} primary_f=1 resources=234")
    return "\n".join(rows)+"\n"


class Wire(unittest.TestCase):
    def test_isolated_imports(self):
        self.assertEqual(paths,sys.path)
        for k,v in before.items():
            self.assertIs(sys.modules.get(k),v)

    def test_first_and_partial_groups(self):
        for n in (1,31,32,33,63,64,65,1234567):
            header = 8+16*len(range(0,n,32))
            self.assertEqual(c.packet_size(n,0),header)
            self.assertEqual(c.packet_size(n,2*n),header+16*n)
            for bad in (-1,2*n+1,False):
                with self.assertRaises(ValueError):
                    c.packet_size(n,bad)

    def test_scope_and_flip_include_warmup_and_direct(self):
        for flip in (False,True):
            rows = fixture(17,flip)+fixture(18,flip)
            result = c.verify_wire(rows,True)
            n = 11*(8 if flip else 13)
            header = 4*(24 if flip else 40)
            self.assertEqual(result["raw_bytes"],2*n*24)
            self.assertEqual(result["wire_bytes"],2*(8*n+6*8+header))
            self.assertEqual(result["ratio"],result["wire_bytes"]/result["raw_bytes"])
            self.assertEqual(result["packets"],8)
            self.assertEqual(sum(result["band_bytes"]),result["bounce_wire_bytes"])
        self.assertGreater(c.verify_wire(fixture(dense=True),True)["ratio"],1.)
        self.assertEqual(c.verify_wire(fixture(enabled=False),False)["ratio"],1.)
        self.assertIsNone(c.verify_wire("",False)["ratio"])

    def test_changed_band_bytes_and_missing_coverage(self):
        source = fixture()
        rows = source.splitlines()
        for wrong in (rows[:-1],rows[1:],rows+[rows[-1]],rows[:1]+rows,
                      [rows[1],rows[0],*rows[2:]]):
            with self.assertRaises(ValueError):
                c.verify_wire(wrong,True)
        for old,new in (("band=1","band=3"),("count=0","count=-1"),("count=0","count=67"),
                        ("lo=8","lo=7"),("hi=11","hi=12"),("width=11","width=10"),
                        ("game_frame=4200","game_frame=4201"),("trace_frame=17","trace_frame=16"),
                        ("bytes=40","bytes=24"),("raw=528","raw=544"),("bytes=3432","bytes=2288"),
                        ("reverse=0","reverse=1"),("segments=4","segments=3")):
            with self.subTest(field=old):
                self.assertIn(old,source)
                with self.assertRaises(ValueError):
                    c.verify_wire(source.replace(old,new,1),True)
        with self.assertRaises(ValueError):
            c.verify_wire(source,False)
        with self.assertRaises(ValueError):
            c.verify_wire(source+fixture(19),True)
        with self.assertRaises(ValueError):
            c.verify_wire("",True)

    def test_raw_half_patterns_preserve_signed_zero_and_alpha(self):
        for a,s,counts in ((0,0,(0,0)),(1,0,(1,0)),(0,0x8000,(0,1)),
                           (1<<63,1<<63,(1,0)),(1<<63,0,(1,1)),(0,1<<63,(0,1)),
                           (0x7e02<<48,0x7e02<<48,(1,0)),(0,0x7c00<<32,(0,1)),
                           (0x3c00<<48,0x3c00<<48|1<<47,(1,1))):
            with self.subTest(around=a,specular=s):
                self.assertEqual(c.encoded_counts(struct.pack("<Q",a),struct.pack("<Q",s)),counts)
                self.assertEqual(c.encoded_counts(struct.pack("<Q",a),struct.pack("<Q",s),True),(1,counts[1]))

    def test_hybrid_modes_and_header_coverage(self):
        self.assertFalse(c.hybrid_mode(dict(compress=True),{},{}))
        for enabled,hybrid in ((True,True),(True,False),(False,False)):
            opts = dict(compress=enabled,hybrid=hybrid)
            env = dict(SB4_P610_HYBRID=str(int(hybrid)))
            self.assertEqual(c.hybrid_mode(opts,env,dict(hybrid=hybrid)),hybrid)
            with self.assertRaises(ValueError):
                c.hybrid_mode(opts,env,dict(hybrid=not hybrid))
        with self.assertRaises(ValueError):
            c.hybrid_mode(dict(compress=False,hybrid=True),dict(SB4_P610_HYBRID="1"),dict(hybrid=True))
        for n in (1,31,32,33,66):
            with self.assertRaises(ValueError):
                c.packet_size(n,n-1,True)
            self.assertEqual(c.packet_size(n,n,True),c.packet_size(n,0)+8*n)
        for flip in (False,True):
            text = fixture(flip=flip,hybrid=True)
            wire = c.verify_wire(text,True,hybrid=True)
            self.assertEqual(wire["around_bytes"],wire["direct_bytes"])
            self.assertEqual(wire["specular_bytes"],(0+1+2+3)*8)
            self.assertEqual(wire["wire_bytes"],wire["header_and_masks_bytes"]+
                             wire["around_bytes"]*2+wire["specular_bytes"])
            with self.assertRaises(ValueError):
                c.verify_wire(fixture(flip=flip),True,hybrid=True)
        with self.assertRaises(ValueError):
            c.verify_wire(fixture(enabled=False),False,hybrid=True)

    def test_recount_catches_consistent_but_forged_count_and_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            (folder/"p2").mkdir()
            b,packets = next(c.frames(fixture(),True))
            a,s = [c.np.zeros((21,11),dtype="<u8") for _ in range(2)]
            a[:8,:]=1  # Primary rows must not count.
            for r in packets:
                a[r["lo"],:r["count"]]=1<<63
                s[r["lo"],:r["count"]]=1<<63
            hashes = {}
            for label,data in (("around",a),("specular",s)):
                raw=data.tobytes()
                (folder/"p2"/f"primary-g4200-t17.split_{label}.bin").write_bytes(raw)
                h=hashlib.sha256(raw).hexdigest()
                hashes[label]=dict(full_sha256=h,split_sha256=h,changed=0,seam=0)
            meta=dict(trace_frame=17,game_frame=4200,role="primary",trace_width=11,trace_height=21,
                      split_y=8,resources=234,slot=1,full_split_equal=True,direct_equal=True)
            sample=dict(meta=meta,images=hashes)
            result=c.audit_packet_counts(folder,sample,b,packets)
            self.assertEqual([x["count"] for x in result["packets"]],[0,1,2,3])
            forged=fixture().replace("count=0","count=1",1).replace("bytes=40","bytes=48",1)
            b,packets = next(c.frames(forged,True))
            with self.assertRaises(ValueError):
                c.audit_packet_counts(folder,sample,b,packets)

            # Every A is sent, even zeros. Only the RGB payload of S
            # changes the retained count when its alpha matches.
            b,packets = next(c.frames(fixture(hybrid=True),True,hybrid=True))
            for r in packets:
                s[r["lo"],:r["band"]] |= c.np.uint64(0x8000)
            raw=s.tobytes()
            (folder/"p2"/"primary-g4200-t17.split_specular.bin").write_bytes(raw)
            h=hashlib.sha256(raw).hexdigest()
            hashes["specular"].update(full_sha256=h,split_sha256=h)
            result=c.audit_packet_counts(folder,sample,b,packets,True)
            self.assertEqual([x["specular"] for x in result["packets"]],[0,1,2,3])
            self.assertEqual([x["around"] for x in result["packets"]],[33,33,33,44])
            with self.assertRaises(ValueError):
                c.audit_packet_counts(folder,sample,b,packets,False)

    def test_retirement_not_required_in_serial_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            log=folder/"game.log"
            rows=[]
            for n in (2,1):
                rows.extend([f"[p63-early] worker=0 trace_frame={n} direct_us=4",
                    f"[p41-dma] worker=0 trace_frame={n} bits=36 period_ns=1000 segments=4 "
                    "copy_ticks=0,2,4,6,6,8,10,12 copy_us=8"])
            log.write_text("\n".join(rows),encoding="utf-8")
            wire=c.verify_wire(fixture(1)+fixture(2),True)
            timing=c.bandwidth(folder,wire,True)
            self.assertEqual(timing["primary_copy_GB_s"],wire["wire_bytes"]/24000)
            log.write_text("\n".join(rows+rows[-1:]),encoding="utf-8")
            with self.assertRaises(ValueError):
                c.bandwidth(folder,wire,True)


if __name__=="__main__":
    unittest.main()
