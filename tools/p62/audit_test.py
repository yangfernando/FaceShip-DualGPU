"""Synthetic, CPU-only checks for P6.2 sparse direct-light readbacks."""
import json
import struct
import tempfile
import unittest
from pathlib import Path

import audit_check as check


class Readback(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.folder = Path(private.name)
        self.path = self.folder/"primary-g100-t9.json"
        self.opts = dict(reverse=False,paths=2,bounces=4)
        self.row = dict(game_frame=100,trace_frame=9,width=16,height=9,lo=4,hi=9,
                        split=4,resources=11,primary_f=1)
        self.counts = [dict(game_frame=100,written=64,skipped=1,retained=1,evaluated=2),
                       dict(game_frame=100,written=80,skipped=0,retained=1,evaluated=3)]
        self.local = [dict(game_frame=100,openness="0,0,0,0,0,0,0,0") for _ in range(2)]
        self.readback = dict(game_frame=100,slot=1,width=16,rows=9,planes=5,bytes=80*144,equal=1)
        self.meta = dict(schema="faceship.p2.v1",role="primary",game_frame=100,trace_frame=9,
                         width=16,rows=9,trace_width=16,trace_height=9,split_y=4,resources=11,slot=1,
                         phase=0,rate=1,paths=2,bounces=4,records=1,record_bytes=172,parts=[1,0,0,0,0,0],
                         pci=check.DEVICES[0][0],uuid=check.DEVICES[0][1],direct_equal=True,full_split_equal=True)
        words = [0]*32
        words[10:16] = [16,9,9,4,0,1]
        words[23:27] = [2,0,1,0]
        self.file("constants").write_bytes(struct.pack("<32I",*words))
        for key,size in (("records",172),("openness",32),("gathered",40),("emits",32)):
            self.file(key).write_bytes(bytes(size))
        direct = bytearray(144*8)
        met = bytearray(struct.pack("<5I",0xffffffff,0,0,0,0)*144)
        for index in (1,100,101):
            struct.pack_into("<I",met,index*20,0)
            struct.pack_into("<4e",direct,index*8,0.5,0.5,0.5,1.0)
        self.file("met").write_bytes(met)
        for plane in check.PLANES:
            for kind in ("full","split"):
                self.file(kind+"_"+plane).write_bytes(direct if plane=="direct" else bytes(144*8))

    def file(self,name):
        return self.path.with_suffix(f".{name}.bin")

    def sample(self):
        self.path.write_text(json.dumps(self.meta),encoding="utf-8")
        return check.sample(self.path,self.opts,self.row,self.readback,self.counts,self.local)

    def test_seven_planes_and_first_hit_counts(self):
        result = self.sample()
        self.assertTrue(result["passed"])
        self.assertEqual(len(result["images"]),7)
        self.assertEqual((result["hits"],result["worker_hits"]),(3,2))

    def test_direct_and_bounce_differences_are_independent(self):
        self.meta.update(direct_equal=False,full_split_equal=False)
        self.readback.update(equal=0)
        for key,pos in (("motion",100),("specular",12)):
            with self.file("split_"+key).open("r+b") as output:
                output.seek(pos*8)
                output.write(struct.pack("<e",0.125))
        result = self.sample()
        self.assertFalse(result["passed"])
        self.assertEqual(result["images"]["motion"]["worker_rows_changed"],1)
        self.assertEqual(result["images"]["specular"]["primary_rows_changed"],1)

    def test_reject_stale_count_and_openness(self):
        self.counts[0]["skipped"] = 0
        with self.assertRaisesRegex(ValueError,"primary work"):
            self.sample()
        self.counts[0]["skipped"] = 1
        self.local[1]["openness"]="1,0,0,0,0,0,0,0"
        with self.assertRaisesRegex(ValueError,"openness"):
            self.sample()

    def test_reject_missing_pixel_or_wrong_guide(self):
        with self.file("split_guide").open("r+b") as f:
            f.write(struct.pack("<4H",*[0xfbff]*4))
        with self.assertRaisesRegex(ValueError,"sentinel"):
            self.sample()
        self.file("split_guide").write_bytes(bytes(60))
        with self.assertRaisesRegex(ValueError,"truncated"):
            self.sample()

    def test_wrong_hit_mask_even_when_all_outputs_equal(self):
        for kind in ("full","split"):
            self.file(kind+"_direct").write_bytes(bytes(144*8))
        with self.assertRaisesRegex(ValueError,"alpha"):
            self.sample()

    def test_segment_seam_at_chunk_boundary(self):
        a,b = self.folder/"a",self.folder/"b"
        a.write_bytes(bytes(256*8))
        data = bytearray(a.read_bytes())
        for y in (111,112,143,144):
            struct.pack_into("<e",data,y*8,1.0)
        b.write_bytes(data)
        result = check.compare_images(a,b,1,256,128,0,128)
        self.assertEqual((result["changed"],result["seam"],result["worker_rows_changed"]),(4,2,2))

    def test_reject_duplicate_trace_records(self):
        line = "[p62-count] trace_frame=3 worker=0 game_frame=9\n"
        with self.assertRaisesRegex(ValueError,"duplicate"):
            check.records(line*2,"p62-count",("trace_frame","worker"))


if __name__=="__main__":
    unittest.main()
