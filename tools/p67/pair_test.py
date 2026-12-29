"""CPU-only checks of the optional pairing hooks, with no build or GPU use."""
from pathlib import Path
import unittest

import pace
import pair


class PairTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = Path(__file__).resolve().parents[2]/"build/p64/src/crates/render/src"
        if not (source/"window/mod.rs").is_file():
            raise unittest.SkipTest("P64 generated reference missing")
        cls.original = pace.transform((source/"window/mod.rs").read_text(encoding="utf-8"))
        cls.window = pair.window(cls.original)
        cls.renderer = pair.renderer((source/"renderer.rs").read_text(encoding="utf-8"))

    def test_fifo_and_gate_preserved(self):
        src = self.window
        self.assertIn("sync_channel::<P67Message>(QUEUE)",src)
        for marker in ("WAITING.fetch_add", "took_one();", "self.frames.try_recv()", "wake(Wake::Frames)"):
            self.assertEqual(self.original.count(marker),src.count(marker))
        sender = src[src.index("let sink: FrameSink"):src.index("Ok(Made { aspect")]
        self.assertLess(sender.index("tx.send(message)"),sender.index("wake(Wake::Frames)"))
        self.assertLess(sender.index("handover.end(shown)"),sender.index("tx.try_send(hint)"))
        self.assertNotIn(".recv()", sender)
        self.assertNotIn(".lock()", sender)

    def test_exact_inputs_and_fallback_order(self):
        src=self.window
        part = src[src.index("fn draw_as_it_came("):src.index("fn draw_again(")]
        markers = ("pace.pairer.take(", "s.ready(before,&frame,camera)", "Pairing::new(before,",
                   "camera_before(&pairing)", "s.prepare(&frame,pace.came_camera)", "motion_from(",
                   "self.renderer.set_motion(", "self.renderer.render_blended(", "s.close_offer()")
        indexes = [part.index(k) for k in markers]
        self.assertEqual(indexes, sorted(indexes))
        self.assertIn("self.before.ptr_eq(",src)
        self.assertIn("self.next.ptr_eq(",src)
        self.assertIn("crate::interpolate::p67_camera(self.camera, camera)",src)
        self.assertIn("f64::to_bits",pair.interpolate(""))
        self.assertIn("self.result.take()?.try_recv()",src)

    def test_original_motion_copy_and_no_second_install(self):
        self.assertEqual(self.renderer.count("worker.motion_before.clone_from(&self.motion_before);"),1)
        self.assertIn("[p67-motion-copy]",self.renderer)
        self.assertIn("[p67-pair]",self.window)
        self.assertRaises(ValueError,pair.window,self.window)


if __name__=="__main__":
    unittest.main()
