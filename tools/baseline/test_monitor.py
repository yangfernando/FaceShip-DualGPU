"""Synthetic, CPU-only checks for monitor.py."""
from pathlib import Path
import tempfile
import unittest

import monitor


class Monitor(unittest.TestCase):
    def setUp(self):
        self.cards = {"00000000-000161A5": {"pci": "01:00.0"},
                      "00000000-0002A931": {"pci": "01:00.0"},
                      "00000000-0001977E": {"pci": "03:00.0"}}

    def row(self, sample, luid="161a5", engine="3D", percent=1.5, pid=111):
        name = f"pid_{pid}_luid_0x00000000_0x{luid}_phys_0_eng_0_engtype_{engine}"
        r = monitor.identify(name, 111, self.cards, percent)
        if r:
            r["sample"] = sample
        return r

    def test_strict_pid_and_counter(self):
        self.assertIsNone(self.row(1, pid=1111))
        self.assertIsNone(self.row(1, percent=float("nan")))
        self.assertIsNone(monitor.identify("pid_111", 111, self.cards, 1))

    def test_alias_and_copy(self):
        rows = [self.row(1), self.row(2, "2a931", "Compute_0"),
                self.row(2, "1977e", "Copy", 98)]
        result = monitor.summarize(rows)
        self.assertEqual(result["single_render_pci"], "01:00.0")
        self.assertEqual(result["render_active_samples"], {"01:00.0": 2})
        self.assertEqual(len(result["engines"]), 3)

    def test_uncertain_cases(self):
        base = [self.row(1), self.row(2)]
        for rows in ([self.row(1), self.row(1)], [self.row(1), self.row(2, percent=0)],
                     base + [self.row(3, "1977e")], base + [self.row(3, "abcde")]):
            self.assertIsNone(monitor.summarize(rows)["single_render_pci"])

    def test_inventory_encodings(self):
        text = "luid,name,render_pci,outputs\n00000000-000161a5,GPU,01:00.0,1\n"
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dxgi.csv"
            for encoding in ("utf-16", "utf-8-sig", "utf-8"):
                p.write_text(text, encoding=encoding)
                self.assertEqual(monitor.inventory(p)["00000000-000161A5"]["pci"], "01:00.0")
            p.write_text(text+"00000000-000161a5,GPU,03:00.0,0\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                monitor.inventory(p)


if __name__ == "__main__":
    unittest.main()
