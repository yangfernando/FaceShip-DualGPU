"""CPU-only PNG fixtures for compare.py."""
import json
from pathlib import Path
import struct
import tempfile
import unittest
import zlib

from compare import compare


def chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def png(width=9, height=9, last=None, level=6):
    pixels = bytearray((b"\0" + b"\0\0\0\xff" * width) * height)
    if last:
        pixels[-4:] = bytes(last)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels, level)) + chunk(b"IEND", b""))


class Compare(unittest.TestCase):
    def setUp(self):
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.a = Path(fixture.name) / "甲" / "images"
        self.b = Path(fixture.name) / "B" / "images"
        self.a.mkdir(parents=True)
        self.b.mkdir(parents=True)

    def pair(self, n, right):
        (self.a / f"frame-{n:06}.png").write_bytes(png())
        (self.b / f"frame-{n}.png").write_bytes(right)

    def test_hash_and_rgba(self):
        self.pair(4, png())
        self.pair(5, png(level=0))
        self.pair(6, png(last=[255, 255, 255, 255]))
        self.pair(7, png(last=[0, 0, 0, 0]))
        result = compare(self.a.parent, self.b)
        self.assertTrue(result["complete"])
        self.assertFalse(result["scene_confirmed"])
        self.assertFalse(result["all_pixels_equal"])
        self.assertEqual(result["changed_pixels"], 2)
        self.assertEqual(result["equal_rgba_frames"], 2)
        self.assertEqual(result["equal_file_frames"], 1)
        self.assertEqual(result["paired"], 4)
        self.assertEqual(result["left"]["resolutions"], {"9x9": 4})
        _, same, rgb, alpha = result["frames"]
        self.assertTrue(same["equal_rgba"])
        self.assertFalse(same["equal_file"])
        self.assertEqual(rgb["changed_rgb"], 1)
        self.assertEqual(rgb["changed_alpha"], 0)
        self.assertAlmostEqual(rgb["mae_rgb8"], 255 / 81)
        # Bottom-right tile contains a single pixel, 0 vs 255.
        self.assertAlmostEqual(rgb["ssim"], (80 + 0.0001 / 1.0001) / 81)
        self.assertEqual(alpha["changed_alpha"], 1)
        self.assertEqual(alpha["changed_rgb"], 0)
        self.assertEqual(alpha["ssim"], 1)

    def test_missing_both_and_plan(self):
        self.pair(4, png(width=8))
        (self.a / "frame-000002.png").write_bytes(png())
        (self.b / "frame-000003.png").write_bytes(png())
        plan = {"command": ["--dump-from", "1", "--dump-to", "6", "--dump-every", "2"]}
        for directory in (self.a, self.b):
            (directory.parent / "plan.json").write_text(json.dumps(plan))
        result = compare(self.a, self.b)
        self.assertFalse(result["complete"])
        self.assertEqual(result["resolution_mismatch"], [4])
        self.assertEqual(result["missing_left"], [3])
        self.assertEqual(result["missing_right"], [2])
        self.assertEqual(result["left"]["missing_from_plan"], [6])
        self.assertEqual(result["right"]["missing_from_plan"], [2, 6])
        self.assertEqual(result["paired"], 0)
        self.assertIsNone(result["min_ssim"])

    def test_no_self_or_duplicate_pairing(self):
        self.pair(1, png())
        with self.assertRaises(ValueError):
            compare(self.a, self.a.parent)
        (self.a / "frame-1.png").write_bytes(png())
        with self.assertRaises(ValueError):
            compare(self.a, self.b)

    def test_range_and_truncation(self):
        self.pair(1, png())
        self.pair(2, png()[:-1])
        result = compare(self.a, self.b, 1, 1)
        self.assertTrue(result["all_pixels_equal"])
        self.assertFalse(result["scene_confirmed"])
        with self.assertRaises(ValueError):
            compare(self.a, self.b)


if __name__ == "__main__":
    unittest.main()
