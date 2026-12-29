"""Synthetic P4 scan tests. These never open a game, driver or Vulkan device."""
import csv
import importlib.util
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch


def load(name):
    spec=importlib.util.spec_from_file_location("_p4_test_"+name,Path(__file__).with_name(name+".py"))
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


scan=load("scan")
fixture=load("test_perf")


def options(*args):
    return scan.parse(["case","--frame","600","--route","title","--warmup","2",
                       "--draws","3","--width","1280","--rate","2","--paths","1",
                       "--splits","50","60",*args])


def synthetic(a):
    # Reuse the complete two-device P4 test fixture. Rotate bridge ownership
    # continuously over the second stage while its local ordinal restarts at 1.
    cases=fixture.suite_log(a)
    lines=cases[cases.index("[p4-stage]"):].splitlines()
    lines=lines[:next(i for i,s in enumerate(lines) if s.startswith("[p4-stage-end]"))+1]
    result=["[p4-sweep] game_frame=600 stages=2","[p4-cut] split=50",*lines,"[p4-cut] split=60"]
    for line in lines:
        line=re.sub(r"\b(trace_frame|first_row)=(\d+)",lambda m:f"{m[1]}={int(m[2])+11}",line)
        if line.startswith("[p3-bridge]"):
            n=scan.perf.fields(line)["trace_frame"]
            line=re.sub(r"\bslot=\d+",f"slot={(n-1)%3}",line)
            line=line.replace("split=180","split=216").replace("bytes=1843200","bytes=1474560")
        if line.startswith("[p3-segment]"):
            i=scan.perf.fields(line)["index"]
            line=re.sub("lo=.+",f"lo={216+36*i} hi={252+36*i}",line)
        if line.startswith("[p3-dispatch]"):
            line=line.replace("=180 ","=216 ")
        result.append(line)
    return result+["[p4-sweep-complete] game_frame=600 stages=2","[p2-mirror] complete draws=23 traces=22"]


def rows(path):
    fixture.frame_log(path,22)
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


class Scan(unittest.TestCase):
    def test_isolated_config(self):
        a=scan.parse(["demo"])
        self.assertEqual((a.warmup,a.draws,a.timeout,a.paths),(300,1000,650,4))
        _,cmd,flags,_=scan.recipe(a,Path.cwd())
        self.assertIn("p4-scan",cmd[0])
        self.assertNotIn("p4-scan",str(fixture.run.build.EXE))
        self.assertNotIn("--timeout",cmd)
        self.assertNotIn("SB4_P4_SUITE",flags)
        self.assertEqual(flags["SB4_P4_SPLITS"],"50,56,59,62,65")
        self.assertEqual(flags["SB4_P2_SPLIT"],"50")
        self.assertEqual(flags["SB4_P3"],"1")
        for args in (["bad","--splits","0"],["bad","--splits","52","52"],["bad","--splits","100"],
                     ["bad","--timeout","0"],["--check","../bad"],["--check","existing","--paths","4"]):
            with self.assertRaises(ValueError):
                scan.parse(args)

    def test_coverage_and_time(self):
        a=options()
        with tempfile.TemporaryDirectory() as td:
            data=scan.analyze(synthetic(a),a,rows(Path(td)/"test.csv"),1)
        first,second=data["stages"]
        self.assertEqual([x["split_y"] for x in data["stages"]],[180,216])
        self.assertEqual(first["last_trace"]+1,second["first_trace"])
        self.assertEqual(first["warmup"]["draws"],2)
        self.assertEqual(second["wall_fps"],[10000]*3)
        self.assertEqual(second["trials"][0]["bytes_per_draw"],1474560)
        self.assertFalse(data["formal_counts"])

    def test_reject_bad_evidence(self):
        a=options()
        original="\n".join(synthetic(a))
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"test.csv"
            for key,changed in (("[p4-cut] split=60","[p4-cut] split=55"),
                                ("bytes=1474560","bytes=1843200"),("lo=216 hi=252","lo=215 hi=252"),
                                ("[p3-timing]","[missing]"),("audit=0","audit=1"),
                                ("split_y=216","split_y=180"),("phase=3","phase=2"),
                                ("trace_frame=12","trace_frame=11"),("signature=ab","signature=ac"),
                                ("traces=22","traces=23"),("pre_us=1","pre_us=2"),
                                ("[p4-sweep-complete]","[missing]")):
                self.assertIn(key,original)
                with self.subTest(key=key),self.assertRaises(ValueError):
                    scan.analyze(original.replace(key,changed,1).splitlines(),a,rows(path),1)
            stale=rows(path)
            stale[-1]["draws"]="18"
            with self.assertRaises(ValueError):
                scan.analyze(original.splitlines(),a,stale,1)
            wrong=original.split("[p4-cut] split=60")
            wrong[1]=wrong[1].replace("geometry=ab","geometry=ac")
            with self.assertRaisesRegex(ValueError,"snapshot changed"):
                scan.analyze("[p4-cut] split=60".join(wrong).splitlines(),a,rows(path),1)

    def test_watchdog_and_no_fallback(self):
        with tempfile.TemporaryDirectory() as td, patch.object(scan.launch,"RUNS",Path(td)), \
                patch.object(scan.launch,"manifest",return_value={"exe":"test"}), \
                patch.object(scan.launch.baseline,"check_disc",return_value={
                    "game_id":"SB4E01","entry":"0x80004050","dol_sha256":scan.perf.old.DOL}), \
                patch.object(scan.launch.p3,"preflight",side_effect=[ValueError("probe failed"),{}]), \
                patch.object(scan.subprocess,"run",side_effect=subprocess.TimeoutExpired("synthetic",5)) as proc:
            a=options("--timeout","5")
            with self.assertRaisesRegex(ValueError,"probe failed"):
                scan.capture(a)
            proc.assert_not_called()
            with self.assertRaises(FileExistsError):
                scan.capture(a)
            a.id="deadline"
            with self.assertRaises(subprocess.TimeoutExpired):
                scan.capture(a)
            self.assertEqual(proc.call_args.kwargs["timeout"],5)
            report=scan.perf.old.read(Path(td)/"deadline/report.json")
            self.assertTrue(report["timeout"])
            self.assertFalse(report["passed"])


if __name__=="__main__":
    unittest.main()
