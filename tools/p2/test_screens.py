"""Verify the launch recipe without starting the game."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import screens


class Screens(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        build = root / "build/p2"
        build.mkdir(parents=True)
        (build / "manifest.json").write_text(json.dumps({"exe": "test"}))
        for stub in (patch.object(screens, "ROOT", root),
                     patch.object(screens.baseline, "check_disc", return_value={"dol_sha256": screens.DOL_HASH}),
                     patch.object(screens.baseline, "sha256", side_effect=lambda p:
                                  screens.STOCK_HASH if "stock" in p.parts else "test")):
            stub.start()
            self.addCleanup(stub.stop)

    def test_exact_route_and_capture_only(self):
        out, plan = screens.prepare(screens.parse(["trial", "--mirror", "--split", "50"]))
        cmd = plan["command"]
        self.assertIn("IslandFleetGalaxy:1@f2620", cmd)
        self.assertEqual(cmd[cmd.index("--nand") + 1], str(out / "nand"))
        self.assertEqual(cmd[cmd.index("--timeout") + 1], "76")
        self.assertEqual(cmd.count("--press"), 17)
        self.assertEqual(cmd.count("--point"), 3)
        self.assertEqual(cmd[-6:], ["--dump-from", "3240", "--dump-to", "4320", "--dump-every", "180"])
        self.assertNotIn("--frame-log", cmd)
        self.assertEqual(plan["env"], {"SB4_PT_RATE": "2", "SB4_PT_PATHS": "1", "SB4_PT_DENOISE": "1",
                                      "SB4_STAGE_ANYWHERE": "1", "SB4_PT_LOG": "1",
                                      "SB4_P2_SPLIT": "50", "SB4_P2_MIRROR": "1"})
        self.assertFalse(out.exists())

    def test_stock_and_full_density(self):
        _, plan = screens.prepare(screens.parse(["trial", "--stock", "--rate", "1"]))
        self.assertEqual(plan["env"]["SB4_PT_RATE"], "1")
        self.assertFalse(plan["reference_rate_matches"])
        self.assertEqual(plan["exe_sha256"], screens.STOCK_HASH)
        self.assertFalse(any(key.startswith("SB4_P2") for key in plan["env"]))
        for args in (["--stock", "--mirror"], ["--split", "100"], ["--stock", "--split", "50"]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                screens.parse(["trial", *args])


if __name__ == "__main__":
    unittest.main()
