"""Pure tests for case construction, rejection and competing predictions."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from contrast_cache import predictions, cache_cases, classify, design
from contrast import build, cases, expand
from contrast_flux import counters
from contrast_score import contrasts, rows


class Tests(unittest.TestCase):
    def test_guest_build_requires_explicit_object(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {}, clear=True):
            root = Path(d)
            with self.assertRaisesRegex(ValueError, "M5OPS"):
                build(root / "guest", False, fs=True)
            obj = root / "m5ops.o"
            obj.touch()
            with patch("contrast.subprocess.run") as run:
                build(root / "guest", False, fs=True, m5ops=obj)
            args = run.call_args_list[0].args[0]
            self.assertIn(str(obj.resolve()), args)
            self.assertIn("-DGEM5_FS", args)

    def test_controller_event_selection(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pmu = root / "domain_ddrc0"
            (pmu / "events").mkdir(parents=True)
            (pmu / "format").mkdir()
            (pmu / "format/event").write_text("config:0-7")
            (pmu / "cpumask").write_text("2-3,6")
            (pmu / "type").write_text("7")
            (pmu / "events/reads").write_text("event=0x10")
            (pmu / "events/writes").write_text("config=9")
            for name in ("domain", pmu.name):
                self.assertEqual(list(counters(name, "reads,writes", root)), [
                    ("domain_ddrc0.reads", 2, 7, 16), ("domain_ddrc0.writes", 2, 7, 9)
                ])
            for name, events in (("../", "a,b"), ("domain", "reads,reads"),
                                 ("domain", "reads"), ("domain", "reads,../b")):
                with self.assertRaises(ValueError):
                    list(counters(name, events, root))
            for encoding in ("config:1-7", "config:0-2"):
                (pmu / "format/event").write_text(encoding)
                with self.assertRaises(ValueError):
                    list(counters("domain", "reads,writes", root))

    def test_prediction(self):
        self.assertEqual(predictions("ABCDAD"), {"tree": "C", "lru": "B", "fifo": "A"})
        for p in design():
            self.assertTrue(set(predictions(p).values()) <= set("ABCD"))
        data = {k: float(k[-1] in ("F", predictions(k[:-3])["tree"])) for k in cache_cases(10)}
        self.assertTrue(
            all(r["observed"] == r["predictions"]["tree"] for r in classify(data).values())
        )
        data["ABCDE-F"] = 0
        self.assertIsNone(classify(data)["ABCD"]["observed"])
        data["ABCDE-F"] = 1
        data["ABCDE-B"] = 0.65
        self.assertIsNone(classify(data)["ABCD"]["observed"])

    def test_cases(self):
        self.assertEqual(expand("0-2,7"), {0, 1, 2, 7})
        for t in ("walk", "early", "late", "probe", "write", "split", "cache", "distance", "fixed"):
            jobs = cases(t, 8186)
            self.assertEqual(len(jobs), len(set(map(tuple, jobs.values()))))
        self.assertEqual(list(cases("early", 2).values()), list(cases("late", 2).values()))
        with self.assertRaises(ValueError):
            cases("walk", 1, "23")
        for _, n, d, mode, laps, seed in cases("fixed", 11).values():
            self.assertGreaterEqual((64 if mode >= 6 else 48) - 14 - d, 0)

    def test_weak_or_unpaired(self):
        v = dict(cycles=[3, 4, 5], misses=[0.2, 0.3, 0.4], count=7)
        f = {"a-random-b": v, "a-alternating-b": v.copy()}
        self.assertIsNone(contrasts(f)["a-random-b"]["exposed_cycles_per_extra_miss"])
        f["a-alternating-b"]["count"] = 4
        self.assertNotIn("a-random-b", contrasts(f))

    def test_no_double_counting(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "plan.json").write_text('{"cpu": 4}')
            row = dict(
                panel="walk",
                case="dense-1",
                invalid=[],
                trial=1,
                start=4,
                end=4,
                enabled=9,
                running=9,
                work=8,
                cs=0,
                faults=0,
                cycles=5,
                sibling_ns=0,
            )
            path = d / "samples.jsonl"
            path.write_text(json.dumps(dict(row, invalid=["SMT"])) + "\n" + json.dumps(row))
            self.assertEqual(list(rows(d)), [row])
            path.write_text(json.dumps(row) + "\n" + json.dumps(row))
            with self.assertRaises(ValueError):
                list(rows(d))


if __name__ == "__main__":
    unittest.main()
