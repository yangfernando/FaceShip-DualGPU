"""CPU-only checks of the P6.3 dispatch patch on the local P6.2 trace source."""
from pathlib import Path
import re
import tempfile
import unittest

import pipeline


class PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.path = Path("crates/render/src/trace.rs")
        cls.tree = pipeline.HERE.parents[1] / "build/p62/src"
        cls.original = (cls.tree / cls.path).read_text(encoding="utf-8")
        cls.output = pipeline.instrument(cls.original)

    def test_only_stage_predicate_and_worker_changed(self):
        # Removing the two new blocks must restore the complete P6.2 source.
        original = self.output
        for start, end in [
            ("            // Read the stage once", "            if p62_active &&"),
            ("                            if p63_active {", "                            for (i, &(lo, hi)) in bands."),
        ]:
            at = original.index(start)
            original = original[:at] + original[original.index(end, at):]
        self.assertEqual(original, self.original)

    def test_continuation_and_sync(self):
        code = self.output
        self.assertEqual(code.count("bridge::p63_export_direct("), 1)
        idx = code.index("bridge::p63_export_direct(")
        self.assertIn("clock.mark(d, cmd, f, 0);\n                        if p3_worker {\n"
                      "                            if p63_active {", code[idx-900:idx])
        body = code[idx:code.index("// The prefix contains prior-frame barriers", idx)]
        self.assertNotRegex(body, r"\bcmd\b|\bmemory_barrier\(")
        self.assertIn("next == vk::CommandBuffer::null() || next == p3_cmd", body)
        self.assertLess(body.index("p3_cmd = next;"), body.index("dispatch_band("))
        self.assertLess(body.index("dispatch_band("), body.index("bridge::export("))
        self.assertEqual(len(re.findall(r"bridge::p41_stamp\(", body)), 2)

    def test_stage_and_capture(self):
        self.assertIn("let p63_active = p3_active && crate::renderer::p63_enabled();", self.output)
        for guard in ["!p62_active", "p41_mode() != 2", "options.rate != 1", "gpu.p41_copy.is_none()"]:
            self.assertIn(guard, self.output)
        self.assertEqual(self.output.count("p62_copy(d,"), 2)
        for old in ("d.cmd_bind_descriptor_sets(cb,", "d.cmd_push_constants(cb,",
                    "for image in [planes[0],planes[1]]", ".p62_copy(d, p3_cmd, targets,"):
            with self.subTest(anchor=old), self.assertRaises(ValueError):
                pipeline.instrument(self.original.replace(old, "/* missing */"))

    def test_archive_only(self):
        with self.assertRaises(ValueError):
            pipeline.patch(self.tree)
        with tempfile.TemporaryDirectory() as name:
            tree = Path(name)
            target = tree / self.path
            target.parent.mkdir(parents=True)
            target.write_text(self.original, encoding="utf-8")
            pipeline.patch(tree)
            self.assertEqual(target.read_text(encoding="utf-8"), self.output)
            with self.assertRaises(ValueError):
                pipeline.patch(tree)
            self.assertEqual(target.read_text(encoding="utf-8"), self.output)


if __name__ == "__main__":
    unittest.main()
