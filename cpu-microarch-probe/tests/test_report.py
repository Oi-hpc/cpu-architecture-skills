"""Offline report checks. All numeric examples are synthetic."""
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
    def test_schematic_uses_only_structural_estimates(self):
        slots = dict(vec=["(8, 12] 次", "measure"], sve_rf=["12 项可分配", "estimate"],
                     pred=["未定", "open"], sve=["1.25 条/周期", "measure"],
                     decode=["~3 条/周期", "estimate"], ras=["未定", "open"])
        svg = diagram(dict(title="Arm", isa="aarch64", labels=slots, rates={"sve": 1.25},
                           units={"vector": 3}, links={"sve_rf": "writes", "vector": "arithmetic"}))
        items = {el.get("data-block"): el for el in ET.fromstring(svg).iter() if el.get("data-block")}
        for metric in ("1.25", "周期", "(8, 12]", "未定", "吞吐"):
            self.assertNotIn(metric, svg)
        self.assertIn("~12 项可分配", svg)
        self.assertNotIn(">FP/Vec<", svg)
        self.assertIn("× ~3", svg)
        self.assertNotIn("256 位", svg)
        self.assertEqual(items["sve_rf"].get("href"), "#writes")
        self.assertEqual(items["vector"].get("href"), "#arithmetic")
        with self.assertRaises(ValueError):
            diagram(dict(title="invalid", units={"alu": 2.5}))
        other = diagram(dict(title="x86", isa="x86_64", labels={"vec": slots["vec"]}))
        for word in ("NEON", "SVE", "NZCV", "1.25"):
            self.assertNotIn(word, other)

    def test_vector_views_share_outlines_but_keep_their_own_evidence(self):
        labels = {"vec": ["19 项", "estimate"], "sve_rf": ["13 项？", "estimate"],
                  "pred": ["7 项", "spec"], "wide": ["2 路？", "estimate"]}
        names = {"vec": "FP / NEON · V 128 位", "sve_rf": "SVE · Z 512 位",
                 "vector": "FP / NEON · 128 位", "wide": "SVE · 512 位"}
        keys = ("vec", "sve_rf", "vector", "wide")
        links = dict(zip(keys, ("v-write", "z-write", "n-exec", "z-exec")))
        for split_fp in (False, True):
            with self.subTest(split_fp=split_fp):
                slots = dict(labels, fp=["17 项", "spec"]) if split_fp else labels
                spec = dict(title="Arm", isa="arm64", labels=slots, names=names,
                            units={"vector": 5}, links=links)
                svg = diagram(spec)
                root = ET.fromstring(svg)
                groups = {g.get("data-views"): g for g in root.findall(".//*[@data-views]")}
                self.assertEqual(set(groups), {"vec sve_rf", "vector wide"})
                for pair, group in groups.items():
                    self.assertEqual(len(group.findall(".//{*}rect")), 1)
                    self.assertEqual([t.text for t in group.findall("{*}text")].count("/"), 1)
                    self.assertEqual([c.get("data-block") for c in group.findall("{*}a")], pair.split())
                    for key in pair.split():
                        self.assertEqual(group.find(f"{{*}}a[@data-block='{key}']").get("href"),
                                         "#" + links[key])
                self.assertIsNotNone(root.find("./*[@data-block='pred']"))
                self.assertEqual(root.find("./*[@data-block='fp']") is not None, split_fp)
                for key, expected in zip(keys, ("~19 项", "~13 项？", "× ~5", "× ~2？")):
                    self.assertIn(expected, root.find(f".//*[@data-block='{key}']/{{*}}text").text)
                self.assertIn("不能相加", svg)

    def test_execution_views_without_register_counts(self):
        spec = dict(title="Arm", isa="aarch64", units={"wide": 3})
        root = ET.fromstring(diagram(spec))
        self.assertIn("× ~3", root.find(".//*[@data-block='wide']/{*}text").text)
        for key in ("vec", "sve_rf", "vector"):
            self.assertNotIn("~", root.find(f".//*[@data-block='{key}']/{{*}}text").text)
        for key in ("vector", "wide"):
            with self.assertRaises(ValueError):
                diagram(dict(spec, units={"wide": 3, key: True}))

    def test_non_sve_diagrams_retain_the_vector_bank(self):
        for isa in ("aarch64", "x86_64"):
            svg = diagram(dict(title="core", isa=isa, units={"vector": 3},
                               labels={"sve_rf": ["", "open"]} if isa == "x86_64" else {}))
            self.assertEqual(svg.count(">FP/Vec<"), 3)
            self.assertNotIn("data-views", svg)
            self.assertNotIn("SVE", svg)

    def test_sve_probe_preserves_uncertainty(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            prf = root / "prf"
            prf.mkdir()
            (root / "inventory.json").write_text('{"machine":"aarch64"}')
            (root / "profile.json").write_text('{"cpu":0,"probes":{"prf":{"status":"measured"}}}')
            (prf / "manifest.json").write_text('{"sve_vl_bytes":64}')
            score = dict(inference={"sve": dict(status="unresolved", first_slow_writes_open_closed=None)},
                         trials=3, unit="cycles/load", curves=[
                             dict(variant="sve", gap=i, slow=2, slow_min=1, slow_max=3) for i in (0, 8)])
            (prf / "score.json").write_text(json.dumps(score))
            arch = adapt(root)["pages"][0]["figures"][0]
            self.assertIn("512 位", arch["names"]["sve_rf"])
            self.assertIn("512 位", arch["names"]["wide"])
            self.assertIn('data-views="vec sve_rf"', diagram(arch))
            self.assertEqual(arch["links"]["sve_rf"], "prf-sve")
            self.assertEqual(arch["labels"]["sve_rf"][1], "open")
            self.assertNotIn("sve", arch["labels"])

    def test_estimate_marker(self):
        svg = diagram(
            dict(title="test", labels={"rob": ["64", "estimate"], "add": ["1.25", "measure"]})
        )
        # Inspect visible labels, whether a block uses one line or two.
        visible = [t.text for t in ET.fromstring(svg).iter("{http://www.w3.org/2000/svg}text")]
        self.assertEqual(sum(v.endswith("~64") for v in visible), 1)
        self.assertNotIn("1.25", svg)
        self.assertNotIn("~1.25", "".join(visible))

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
                        peer=7,
                        probes=dict(prf=dict(status="unavailable")),
                        pending=["fetch"],
                    )
                )
            )
            (root / "inventory.json").write_text('{"machine":"x86_64"}')
            data = adapt(root)
            self.assertIn("7", data["context"])
            self.assertIn("fetch", data["pages"][0]["intro"])
            self.assertNotIn("~64", str(data["pages"]))
        h = {
            "caches": [
                dict(
                    level=3,
                    kind="Unified",
                    shared="2-3,5",
                    size="4096K",
                    ways=8,
                    sets=4096,
                    line_bytes=64,
                )
            ]
        }
        self.assertFalse(inventory_labels(h, 4))
        self.assertIn("2 MiB", inventory_labels(h, 3)["l3"][0])

    def test_twin_time_and_work(self):
        def thread(cpu, start):
            return dict(
                begin=start,
                end=start + 1000,
                cpu=cpu,
                enabled=1000,
                running=1000,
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
