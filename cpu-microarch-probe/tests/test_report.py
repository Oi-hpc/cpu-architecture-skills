"""Offline checks for the report inputs, counters and evidence boundaries."""
import csv
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys
import tempfile
import unittest
from xml.etree import ElementTree as ET

scripts = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(scripts))
# Python's standard library also provides a profile module, sometimes preloaded by pytest.
spec = spec_from_file_location("cpu_probe_profile", scripts / "profile.py")
profile = module_from_spec(spec)
spec.loader.exec_module(profile)
strategy_result = profile.strategy_result
from review_probe import kernels, summarize, reject
from review_result import panels
from uarch_map import diagram
from uarch_figures import draw
from uarch_profile import adapt, inventory_labels
from uarch_report import page, matrix, curve, series, render


class ReportTests(unittest.TestCase):
    def test_estimate_marker(self):
        svg = diagram(
            dict(title="test", labels={"rob": ["384", "estimate"], "add": ["5.82", "measure"]})
        )
        self.assertIn(">~384<", svg)
        self.assertIn(">5.82<", svg)
        self.assertNotIn("~5.82", svg)

    def test_smt_denominators(self):
        names = ["frontend", "memory", "rename"]
        with tempfile.TemporaryDirectory() as d:
            tasks, jobs = kernels(Path(d), names, False)
        plan = dict(panels=names, topology={"cpu": 2}, peer=3, trials=5)
        points = []
        for i, mode, *_ in jobs:
            item = tasks[i]
            rate = 10 if mode == "alone" else 15
            if item["name"] == "read" and item["x"] == 128 and mode == "alone":
                rate = 5
            points.append(
                dict(
                    name=item["name"],
                    x=item["x"],
                    mode=mode,
                    front=[3],
                    second=[3],
                    core_per_ns=[rate],
                )
            )
        p = panels(plan, {"points": points})[-1]
        self.assertEqual(p["id"], "smt")
        self.assertEqual(p["figures"][0]["data"][-1][1], 50)
        lines = p["figures"][1]["series"]
        self.assertEqual([dict(s["data"])[64] for s in lines[:2]], [1.5, 3])
        for item in points:
            if item["name"] == "read" and item["mode"] == "alone" and item["x"] == 128:
                del item["core_per_ns"]
        self.assertNotIn("smt", [p["id"] for p in panels(plan, {"points": points})])

    def test_masks_and_replay(self):
        fig = matrix("位置 < 4", "ns", "周期", [1, 2], [4, 8], [[0, None], [0.3, 1]])
        a = page("branch", "方向", "周期 & 位置", "", [fig], [], "x.csv")
        data = dict(version=1, platform="<script>", context="lab", pages=[a])
        with tempfile.TemporaryDirectory() as d:
            x = Path(d) / "a"
            render(data, x)
            with (x / "points.csv").open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            self.assertEqual([r["value"] for r in rows], ["0", "", "0.3", "1"])
            ET.parse(x / "figures/branch-1.svg")
            y = Path(d) / "b"
            render(json.loads((x / "data.json").read_bytes()), y)
            self.assertEqual((x / "report.html").read_bytes(), (y / "report.html").read_bytes())
            self.assertNotIn(b"<script></b>", (x / "report.html").read_bytes())
            with self.assertRaises(FileExistsError):
                render(data, x)

    def test_no_smoothing_or_clipping(self):
        fig = curve("a", "ns", "sites", [series("s", [[1, 2], [2, None], [3, 4]])])
        self.assertEqual(draw(fig).count("<polyline"), 2)
        for pts in ([[0, 0], [1, 5]], [[1, 1], [1, 2]], [[1, 5, 6, 7]], [[1, float("inf")]]):
            with self.assertRaises(ValueError):
                draw(curve("a", "ns", "sites", [series("s", pts)], log=True))
        with self.assertRaises(ValueError):
            draw(matrix("m", "ns", "x", [1], [1], [[12]], scale=[0, 10]))
        sparse = matrix("m", "ns", "x", [1, 2], [1, 2], [[1, 2], [3, None]])
        sparse["kind"] = "surface"
        self.assertNotIn("<polygon", draw(sparse, True))

    def test_profile_missing_and_peer(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "summary.json").write_text('{"tlb":{"unavailable":1}}')
            self.assertEqual(strategy_result(root)["status"], "partial")
            (root / "profile.json").write_text(
                json.dumps(
                    dict(
                        cpu=1,
                        peer=19,
                        probes=dict(prf=dict(status="unavailable")),
                        pending=["fetch"],
                    )
                )
            )
            (root / "inventory.json").write_text('{"machine":"x86_64"}')
            data = adapt(root)
            self.assertIn("19", data["context"])
            self.assertIn("fetch", data["pages"][0]["intro"])
            self.assertNotIn("384", str(data["pages"]))
        h = {
            "caches": [
                dict(
                    level=3,
                    kind="Unified",
                    shared="2-3,5",
                    size="23296K",
                    ways=19,
                    sets=16384,
                    line_bytes=64,
                )
            ]
        }
        self.assertFalse(inventory_labels(h, 4))
        self.assertIn("19 MiB", inventory_labels(h, 3)["l3"][0])

    def test_twin_time_and_work(self):
        def thread(cpu, start):
            return dict(
                begin=start,
                end=start + 1000,
                cpu=cpu,
                enabled=950,
                running=950,
                inst=101,
                cycles=200,
                blocks=1,
                switches=0,
                faults=0,
            )

        plan = dict(
            tasks=[dict(name="mov", x=1, reps=10, work=10, trip=10, unit="ops/cycle")],
            jobs=[[0, "twin", 0, 0, 0]],
            topology=dict(cpu=8),
            peer=9,
            trials=1,
        )
        row = dict(
            job=0,
            trial=0,
            samples=[thread(8, 0), thread(9, 30)],
            sibling=0,
            other=0,
            khz=[None, None],
            reject=[],
        )
        item = summarize(plan, [row])["points"][0]
        self.assertEqual(item["core_per_ns"][0], 200 / 1030)
        self.assertEqual(item["second"][0], 0.5)
        with self.assertRaises(ValueError):
            summarize(plan, [row, row])
        row["samples"][1].update(enabled=2**64 - 1, running=2**64 - 1)
        self.assertIn("counters", reject(row, plan))
        with self.assertRaises(ValueError):
            summarize(plan, [row])
        row["samples"][1] = thread(9, 200)
        self.assertIn("overlap", reject(row, plan))
        row["samples"][1] = thread(9, 30)
        row["sibling"] = None
        self.assertIn("activity", reject(row, plan))
        plan["trials"] = 2
        self.assertEqual(summarize(plan, [])["unavailable"], 1)
        plan["jobs"][0][1] = "tiny"
        row["sibling"] = 0
        self.assertNotIn("core_per_ns", summarize(plan, [row])["points"][0])

    def test_generator(self):
        with tempfile.TemporaryDirectory() as d:
            tasks, jobs = kernels(Path(d), ["frontend", "memory", "forward", "rename"], True)
            self.assertEqual(sum(tasks[i]["name"] == "copy" for i, *_ in jobs), 8192)
            for i, mode, peer, _, _ in jobs:
                t = tasks[i]
                if mode == "twin" and t["name"] in ("btb", "code"):
                    self.assertNotEqual(i, peer)
                    self.assertEqual(t, tasks[peer])
                if t["name"] == "ring":
                    self.assertEqual(t["reps"] * t["work"] * 64 % t["ring"], 0)
                if t["name"] == "seven":
                    self.assertEqual(t["reps"] % 8, 0)
