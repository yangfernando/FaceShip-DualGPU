"""CPU-only synthetic tests for tools/p2/check.py. Never call the game or Vulkan."""

import importlib.util
import json
import math
import struct
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
P2 = ROOT / "tools/p2"


def load_script(name):
    spec = importlib.util.spec_from_file_location("_p2_test_" + name, P2 / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# check.py imports its sibling build.py and prepends the project's private NumPy.
# Keep both path changes and the generic module name local to this import.
saved_path = sys.path.copy()
saved_build = sys.modules.get("build")
try:
    sys.modules["build"] = load_script("build")
    check = load_script("check")
finally:
    sys.path[:] = saved_path
    if saved_build is None:
        sys.modules.pop("build", None)
    else:
        sys.modules["build"] = saved_build


CARDS = {
    "primary": ("01:00.0", "d0f51a41a2a7e01d0adb68bdf0545829"),
    "worker": ("03:00.0", "add2d63fe1730773e0da7805d10d706e"),
}
OPTS = dict(width=1280, rate=2, paths=1, split=50, mirror=False, frames=[3800], route="sky")


def timer(role="primary", **changes):
    fields = dict(trace_frame=1, slot=0, worker=int(role == "worker"), pci=CARDS[role][0],
                  width=640, height=5, rate=2, phase=3, split=2, audit=1,
                  top_us="1.000000", bottom_us="2.500000", bits=64, period_ns=1,
                  tick0=1000000, tick1=1001000, tick2=1003500, game_frame=3800, paths=1)
    fields.update(changes)
    return "[p2-split] " + " ".join(f"{key}={value}" for key, value in fields.items()) + "\n"


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def capture(folder, role="primary", serial=1):
    """Two records, one emitter and one hit, with odd height and phase rotation."""
    meta = dict(schema="faceship.p2.v1", role=role, pci=CARDS[role][0], uuid=CARDS[role][1],
                game_frame=3800, trace_frame=serial, slot=(serial-1) % 2, resources=12345,
                width=1280, rows=9, rate=2, paths=1, bounces=4, phase=(0, 3, 1, 2)[serial % 4],
                trace_width=640, trace_height=5, split_y=2, records=2, record_bytes=172,
                textures=3, samplers=1, parts=[1, 1, 0, 0, 0, 0], full_split_equal=True)
    path = folder / "p2" / f"{role}-g3800-t{serial}.json"
    words = [0] * 32
    words[10:16] = [1280, 9, serial, 4, 0, 2]
    words[23:27] = [1, 0, 2, meta["phase"]]
    blobs = dict(
        constants=struct.pack("<32I", *words),
        records=bytes(344),
        met=struct.pack("<4If", 0, 0, 0, 0, 1.0) + struct.pack("<5I", 0xffffffff, 0, 0, 0, 0)*(1280*9-1),
        emits=bytes(64),
        gathered=bytes(64) + struct.pack("<3I", 1, 0, 0),
        openness=struct.pack("<IIfIIIfI", 0, 1, 0.5, 1, 0, 1, 0.25, 0),
    )
    for mode in ("full", "split"):
        for plane in ("around", "specular"):
            blobs[f"{mode}_{plane}"] = bytes(640*5*8)
    for name, blob in blobs.items():
        path.with_suffix(f".{name}.bin").write_bytes(blob)
    save(path, meta)
    return path


class P2(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        (self.folder / "p2").mkdir()

    def launch(self, text, **overrides):
        opts = {**OPTS, **overrides}
        env = dict(SB4_P2_SPLIT=str(opts["split"]), SB4_PT_RATE="2", SB4_PT_PATHS="1")
        if opts["frames"]:
            env["SB4_P2_FRAMES"] = ",".join(map(str, opts["frames"]))
        if opts["mirror"]:
            env["SB4_P2_MIRROR"] = "1"
        save(self.folder / "plan.json", dict(options=opts, env=env, build=dict(commit=check.COMMIT, exe="a"*64),
                                             exe_sha256="a"*64))
        save(self.folder / "report.json", dict(passed=True, exit_code=2))
        dual = str(opts["mirror"]).lower()
        header = f"[p2-device] worker=false pci={CARDS['primary'][0]} uuid={CARDS['primary'][1]} luid=0011 family=0 mirror={dual}\n"
        if opts["mirror"]:
            header += f"[p2-device] worker=true pci={CARDS['worker'][0]} uuid={CARDS['worker'][1]} luid=0033 family=0 mirror=true\n"
            header += "[p2-mirror] primary_device=0x1 queue=0x2 worker_device=0x3 queue=0x4 staging=separate\n"
            header += "[p2-mirror] ready master=01:00.0 worker=03:00.0 worker_surface=false worker_swapchain=false\n"
            text += f"[p2-mirror] complete draws=10 traces={text.count('worker=1')}\n"
        (self.folder / "game.log").write_text(header + text, encoding="utf-8")

    def test_timer_wrap_and_bad_tick_difference(self):
        wrapped = timer(bits=32, tick0=(1<<32)-300, tick1=700, tick2=3200)
        data = check.timers(wrapped, OPTS)
        self.assertEqual(data["primary", 1][:4], (3800, 1, 0.001, 0.0025))
        for changes in (dict(tick1=1000999), dict(tick2=1000000), dict(period_ns=0.5),
                        dict(period_ns=0), dict(period_ns="nan"), dict(bits=0), dict(bits=65),
                        dict(tick0=-1), dict(tick1=2**64+1001000), dict(slot=3), dict(slot=-1),
                        dict(audit=2), dict(worker=-1), dict(width=639), dict(height=0),
                        dict(bottom_us="nan"), dict(top_us="inf"), dict(phase=2), dict(split=3),
                        dict(rate=1), dict(paths=2), dict(pci="03:00.0")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                check.timers(timer(**changes), OPTS)
        for text in (timer()+timer(), timer()+"[p2-split-error] query failed"):
            with self.assertRaises(ValueError):
                check.timers(text, OPTS)

    def test_device_log_and_exit(self):
        capture(self.folder)
        capture(self.folder, "worker")
        self.launch(timer()+timer("worker"), mirror=True)
        path = self.folder/"game.log"
        original = path.read_text(encoding="utf-8")
        for old, new in (("luid=0033", "luid=0011"), (CARDS["worker"][1], CARDS["primary"][1]),
                         ("worker_surface=false", "worker_surface=true"), ("traces=1", "traces=2"),
                         ("[p2-device]", "[missing]")):
            path.write_text(original.replace(old, new), encoding="utf-8")
            with self.subTest(old=old), self.assertRaises(ValueError):
                check.evaluate(self.folder)
        for error in ("[p2-error] idle failed", "[p2-readback] write failed", "[crash]"):
            path.write_text(original + error, encoding="utf-8")
            with self.subTest(error=error), self.assertRaises(ValueError):
                check.evaluate(self.folder)

    def test_selection_plan_mismatch(self):
        capture(self.folder)
        self.launch(timer())
        path = self.folder / "plan.json"
        original = check.load(path)
        for key, value in (("SB4_P2_SPLIT", "60"), ("SB4_P2_MIRROR", "1"), ("SB4_P2_FRAMES", "3801")):
            save(path, {**original, "env": {**original["env"], key: value}})
            with self.subTest(key=key), self.assertRaises(ValueError):
                check.evaluate(self.folder)

    def test_seam_edges_across_128_row_chunk(self):
        w, h, split = 7, 259, 130
        left, right = self.folder/"a.bin", self.folder/"b.bin"
        image = bytearray(w*h*8)
        left.write_bytes(image)
        right.write_bytes(image)
        self.assertEqual(check.compare_images(left, right, w, h, split)["changed"], 0)
        # Seam is [114, 146). Two of these four changed pixels are inside.
        for y in (113, 114, 145, 146):
            struct.pack_into("<4e", image, (y*w+3)*8, 1.0, 0.0, 2.0, 0.0)
        right.write_bytes(image)
        diff = check.compare_images(left, right, w, h, split)
        self.assertEqual((diff["changed"], diff["seam"], diff["first"]), (4, 2, [3, 113]))
        self.assertEqual(diff["max_abs"], 2.0)
        self.assertAlmostEqual(diff["rmse"], math.sqrt(20 / (w*h*4)))

    def test_equal_but_unwritten_or_nonfinite(self):
        path = self.folder / "plane.bin"
        for bits in (0xfbff, 0x7c00, 0x7e01):
            path.write_bytes(bytes(7*128*8) + struct.pack("<H", bits)*4*7)
            with self.subTest(bits=bits), self.assertRaises(ValueError):
                check.compare_images(path, path, 7, 129, 127)

    def test_mirror_and_two_trace_draws_on_one_game_frame(self):
        text = ""
        for role in CARDS:
            capture(self.folder, role)
            capture(self.folder, role, serial=2)
            text += timer(role) + timer(role, trace_frame=2, phase=1, slot=1)
        self.launch(text, mirror=True)
        report = check.evaluate(self.folder)
        self.assertTrue(report["passed"])
        self.assertEqual(set(report["pairs"]), {1, 2})
        self.assertEqual(len(report["captures"]), 4)
        self.assertEqual(report["captures"][0]["hits"], 1)
        self.assertEqual(report["captures"][0]["lights"], [0])

    def test_partition_difference_despite_equal_flag(self):
        path = capture(self.folder)
        self.launch(timer())
        image = path.with_suffix(".split_around.bin")
        with image.open("r+b") as f:
            f.seek(2*640*8)
            f.write(struct.pack("<e", 1))
        report = check.evaluate(self.folder)
        self.assertFalse(report["passed"])
        self.assertEqual(report["captures"][0]["partition"]["around"]["seam"], 1)
        self.assertIn("partition", report["errors"][0])

    def test_correct_partition_wrong_worker_content_or_version(self):
        capture(self.folder)
        worker = capture(self.folder, "worker")
        self.launch(timer() + timer("worker"), mirror=True)
        for mode in ("full", "split"):
            with worker.with_suffix(f".{mode}_specular.bin").open("r+b") as f:
                f.write(struct.pack("<e", 0.5))
        save(worker, {**check.load(worker), "resources": 6789})
        report = check.evaluate(self.folder)
        self.assertFalse(report["passed"])
        self.assertIn("resources", report["pairs"][1]["fields"])
        self.assertIn("full_specular", report["pairs"][1]["buffers"])
        self.assertEqual(report["pairs"][1]["outputs"]["specular"]["changed"], 1)

    def test_missing_readback_or_timer_or_drift(self):
        for text, opts in (
            (timer(), {}), (timer(audit=0), {}), (timer(trace_frame=2, phase=1), {}),
            (timer(), {"mirror": True}), (timer()+timer("worker", game_frame=3801), {"mirror": True}),
        ):
            with self.subTest(text=text, opts=opts), self.assertRaises(ValueError):
                self.launch(text, **opts)
                check.evaluate(self.folder)
        path = capture(self.folder)
        self.launch(timer())
        path.with_suffix(".split_around.bin").write_bytes(bytes(123))
        with self.assertRaisesRegex(ValueError, "length"):
            check.evaluate(self.folder)

    def test_device_metadata_layout_and_budget(self):
        path = capture(self.folder)
        original = check.load(path)
        for key, value in dict(pci=CARDS["worker"][0], uuid=CARDS["worker"][1], game_frame=3801,
                               width=1279, trace_height=4, split_y=3, bounces=2, paths=4, phase=0,
                               records=3, parts=[1, 1, 0], full_split_equal=False).items():
            save(path, {**original, key: value})
            with self.subTest(key=key):
                if key == "full_split_equal":
                    self.launch(timer())
                    self.assertFalse(check.evaluate(self.folder)["passed"])
                else:
                    with self.assertRaises(ValueError):
                        check.sample(path, OPTS)

    def test_constants_vs_metadata(self):
        path = capture(self.folder)
        constants = path.with_suffix(".constants.bin")
        raw = constants.read_bytes()
        for index in (10, 11, 12, 13, 15, 23, 25, 26):
            mutated = bytearray(raw)
            mutated[4*index] ^= 1
            constants.write_bytes(mutated)
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "constants"):
                check.sample(path, OPTS)

    def test_hit_or_emitter_out_of_range_and_invalid_openness(self):
        path = capture(self.folder)
        for key, offset, data in [("met", 0, struct.pack("<I", 2)),
                                  ("gathered", 64, struct.pack("<3I", 2, 0, 0)),
                                  ("gathered", 64, struct.pack("<3I", 1, 2, 0)),
                                  ("openness", 24, struct.pack("<f", float("nan")))]:
            file = path.with_suffix(f".{key}.bin")
            original = file.read_bytes()
            with file.open("r+b") as f:
                f.seek(offset)
                f.write(data)
            with self.subTest(key=key), self.assertRaises(ValueError):
                check.sample(path, OPTS)
            file.write_bytes(original)

    def test_timing_separated_from_capture(self):
        self.launch(timer(audit=0) + timer(trace_frame=2, slot=1, game_frame=3801, phase=1, audit=0), frames=None)
        valid = check.evaluate(self.folder, [3800, 3801])
        self.assertTrue(valid["passed"])
        self.assertEqual(valid["summary"]["primary"]["count"], 2)
        self.assertAlmostEqual(valid["summary"]["primary"]["top_share"], 1/3.5)
        with self.assertRaises(ValueError):
            check.evaluate(self.folder, [3800, 3802])
        self.launch(timer())
        with self.assertRaises(ValueError):
            check.evaluate(self.folder, [3800, 3800])


if __name__ == "__main__":
    unittest.main()
