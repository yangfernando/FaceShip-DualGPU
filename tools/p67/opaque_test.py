"""CPU-only checks. Same-frame GPU readback remains the image gate."""
from pathlib import Path
import re
import shutil
import tempfile
import unittest

import opaque

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT/"build/p67/src"


@unittest.skipUnless((SOURCE/"crates/render/shaders/pathtrace.wgsl").is_file(),
                     "P6.7 generated source needed")
class OpaqueTests(unittest.TestCase):
    def test_shader_edits_are_confined(self):
        source = (SOURCE/"crates/render/shaders/pathtrace.wgsl").read_text(encoding="utf-8")
        generated = opaque.shader(source)
        helper = (opaque.HERE/"opaque_hit.wgsl").read_text(encoding="utf-8")
        shadow = (opaque.HERE/"opaque_shadow.wgsl").read_text(encoding="utf-8")
        self.assertIn("RayDesc(flags, mask, t_min, t_max, origin, dir)",helper)
        self.assertIn("rayQueryGetCommittedIntersection(&q)",helper)
        self.assertEqual(helper.count("rayQueryProceed(&q)"),1)
        self.assertNotIn("RAY_FLAG_FORCE_OPAQUE",helper+shadow)
        self.assertIn("if ((shadow_flags & RAY_FLAG_CULL_NO_OPAQUE) != 0u && (mask & MASK_SEE_THROUGH) == 0u)",shadow)
        self.assertIn("select(RAY_FLAG_TERMINATE_ON_FIRST_HIT, RAY_FLAG_NONE, nearest) | flags | shadow_flags",shadow)
        self.assertIn("if (solid.found && is_lid(solid))",shadow)
        self.assertIn("start = solid.t + 0.02;",shadow)
        for token in ("blocked = true;","blocked_front = solid.front;","blocked_t = solid.t;",
                      "blocked_by_player = (records[solid.record].flags & PLAYER) != 0u;"):
            self.assertIn(token,shadow)
        branch = """
    if ((flags & RAY_FLAG_CULL_NO_OPAQUE) != 0u) {
        return p67_opaque_hit(origin, dir, t_min, t_max, flags, mask);
    }"""
        self.assertEqual(generated.replace(helper+"\n","").replace(shadow+"\n","").replace(branch,""),source)
        self.assertEqual(source[source.index("fn cs_bounce("):],generated[generated.index("fn cs_bounce("):])
        with self.assertRaises(ValueError):
            opaque.shader(source.replace("shadow_flags = RAY_FLAG_CULL_NO_OPAQUE;",""))

    def test_audit_and_selection(self):
        # A previous invocation by the build driver may have already applied
        # the optional patch. Rebuild the input from P6.6 in that case.
        with tempfile.TemporaryDirectory() as loc:
            tree = Path(loc)
            installed = (SOURCE/"crates/render/shaders/opaque_bounce.wgsl").exists()
            base = ROOT/"build/p66/src" if installed else SOURCE
            for name in ("crates/render/src/trace.rs","crates/render/src/renderer.rs",
                         "tools/shaders/src/main.rs","crates/render/shaders/pathtrace.wgsl"):
                (tree/name).parent.mkdir(parents=True,exist_ok=True)
                shutil.copyfile(base/name,tree/name)
            main = tree/"crates/render/src/trace.rs"
            if installed:
                import direct, direct_compact, secondary
                direct.patch(tree)
                direct_compact.patch(tree)
                text = main.read_text(encoding="utf-8").replace('eprintln!("[p3-dispatch]', 'crate::p66_emit!("[p3-dispatch]')
                main.write_text(text,encoding="utf-8")
                secondary.patch(tree)
            native = tree/"crates/render/shaders/pathtrace.wgsl"
            raw = native.read_bytes()
            before = main.read_text(encoding="utf-8")
            opaque.patch(tree)
            after = main.read_text(encoding="utf-8")
            self.assertEqual(raw,native.read_bytes())
            for begin,end in (("if n == 0 && p62_active {","if n == 0 && local {"),
                              ("if full && !p62_active {","if let Some(job) = p67_secondary.as_ref()")):
                self.assertIn(before[before.index(begin):before.index(end,before.index(begin))],after)
            self.assertIn("entries.push((variant,c\"cs_bounce\",layout,false))",after)
            self.assertIn("p67.is_some() && crate::renderer::p67_opaque()",after)
            self.assertEqual(len(re.findall(r"cmd_bind_pipeline\(cb, vk::PipelineBindPoint::COMPUTE, physical_pipeline\)",after)),1)
            self.assertEqual(before.count("d.cmd_dispatch("),after.count("d.cmd_dispatch("))
            with self.assertRaises(ValueError):
                opaque.instrument(before+"vk::GeometryTypeKHR::AABBS")
            with self.assertRaises(ValueError):
                opaque.patch(tree)


if __name__=="__main__":
    unittest.main()
