"""CPU-only P2 checks using the locked source and artificial buffer fixtures."""
from pathlib import Path
import shutil
import struct
import tempfile
import unittest

import split
from split_emitters import audit

ROOT = Path(__file__).resolve().parents[2]
RENDER = Path("crates/render")
SHADER = RENDER / "shaders/pathtrace.wgsl"
TRACE = RENDER / "src/trace.rs"


def sources(test, stable):
    temp = tempfile.TemporaryDirectory()
    test.addCleanup(temp.cleanup)
    tree = Path(temp.name)
    for path in [TRACE, SHADER]:
        (tree / path).parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "stock" / path, tree / path)
    split.patch(tree, stable_emitters=stable)
    return (tree / TRACE).read_text(encoding="utf-8"), (tree / SHADER).read_text(encoding="utf-8")


def fixture(ids):
    # Solid #0 and #3 emit. Non-solid #1 is a frame tag, #2 has no area.
    records, emits, gathered = bytearray(4*172), bytearray(4*32), bytearray(4*36+4)
    for r in range(4):
        struct.pack_into("<I", records, 172*r + 112, 3)
        struct.pack_into("<I", records, 172*r + 156, 0 if r == 1 else 1024)
    for r in [0, 3]:
        struct.pack_into("<8f", emits, 32*r, 1, 1, .25, 0, .5, 0, 0, 0)
        struct.pack_into("<7f", gathered, 32*r, 2, .5, 0, 1, .5, 0, 2)
    struct.pack_into("<f", emits, 32, 215.0)
    struct.pack_into("<I", gathered, 32 + 28, 4)
    struct.pack_into(f"<I{len(ids)}I", gathered, 128, len(ids), *ids)
    return records, emits, gathered


class Split(unittest.TestCase):
    def test_partition_changes_only_bounce_entry(self):
        rust, source = sources(self, False)
        original = (ROOT / "stock" / SHADER).read_text(encoding="utf-8")
        entry = "fn cs_bounce(@builtin(global_invocation_id) id: vec3<u32>) {"
        self.assertEqual(source.replace(split.BOUNCE, entry), original)
        self.assertIn("p2_local.y + (trace.corners & 65535u)", source)
        self.assertIn("id.y >= (trace.corners >> 16u)", source)
        self.assertIn("std::mem::offset_of!(Constants, corners)", rust)
        self.assertIn("p2_set_rows(constants.corners.to_ne_bytes())", rust)
        flow = ["// P2_READBACK_FULL", "float32: [-65504.0; 4]", "p2_timer.mark(d, cmd, f, 0)",
                "p2_set_rows(p2_bounds(lo, hi))", "p2_timer.mark(d, cmd, f, i as u32 + 1)",
                "// P2_READBACK_SPLIT", "self.denoise(gpu, cmd"]
        positions = [rust.index(marker) for marker in flow]
        self.assertEqual(sorted(positions), positions)

    def test_phase_coverage_both_axes(self):
        for width, rows in [(1, 1), (2, 1), (7, 9), (17, 15), (33, 37)]:
            for rate in [1, 2]:
                w, h = (width + rate - 1) // rate, (rows + rate - 1) // rate
                for percentage in [1, 25, 47, 50, 75, 99]:
                    pixels = []
                    cut = min(h - 1, max(1, h * percentage // 100))
                    for phase in ([0] if rate == 1 else [0, 3, 1, 2]):
                        outputs = []
                        for start, end in ((0, cut), (cut, h)):
                            word = start | (end << 16)
                            for local_y in range(((end - start + 7) // 8) * 8):
                                y = local_y + (word & 65535)
                                if y >= word >> 16:
                                    continue
                                for x in range(((w + 7) // 8) * 8):
                                    if x >= w:
                                        continue
                                    outputs.append(y * w + x)
                                    px, py = rate*x + phase % rate, rate*y + phase // rate
                                    if px < width and py < rows:
                                        pixels.append(py*width + px)
                        self.assertEqual(outputs, list(range(w*h)))
                    self.assertEqual(sorted(pixels), list(range(width * rows)))

    def test_stable_sampling_and_membership_unchanged(self):
        rust, source = sources(self, True)
        stock = (ROOT / "stock" / SHADER).read_text(encoding="utf-8")
        sample = stock.split("fn cs_material(", 1)[1].split(") {", 1)[1].split("    let at = r * 8u;", 1)[0]
        self.assertIn(sample, source)
        end = stock.split("fn cs_material_end(", 1)[1].split("    let r = id.x;\n", 1)[1]
        self.assertIn(end.split("// Where the list of the draws", 1)[0], source)
        self.assertNotIn("gather_in(", source)
        self.assertEqual(source.count("atomicMax(&gathered[h.record * 8u + 7u], r + 1u)"), 1)
        wrapper = source.split("fn cs_material(", 1)[1].split("workgroupBarrier();", 1)[0]
        self.assertIn("p2_material_sample(group, i);", wrapper)
        self.assertNotIn("return;", wrapper)
        self.assertIn("for (var k = 0u; k < MATERIAL_TRIES; k++)", source)
        self.assertIn("@workgroup_size(1)\nfn cs_material_end()", source)
        self.assertIn("d.cmd_dispatch(cmd, 1, 1, 1); // P2 deterministic", rust)

    def test_stable_list_and_weighted_colors(self):
        result = audit(*fixture([0, 3]), ordered=True)
        self.assertEqual(result, {"weighted_records": 2, "emitters": 2, "ascending": True})
        self.assertFalse(audit(*fixture([3, 0]), ordered=False)["ascending"])
        for ids in ([0], [3, 0], [3, 3], [0, 1], [0, 2]):
            with self.assertRaises(ValueError):
                audit(*fixture(ids), ordered=True)
        records, emits, gathered = fixture([0, 3])
        struct.pack_into("<f", emits, 4, .9)
        with self.assertRaisesRegex(ValueError, "weighted sample totals"):
            audit(records, emits, gathered, ordered=True)


if __name__ == "__main__":
    unittest.main()
