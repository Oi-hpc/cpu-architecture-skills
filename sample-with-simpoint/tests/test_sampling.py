"""Synthetic CLI regression for pairing, provenance, warmup and coverage."""
import csv
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"


class SamplingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.manifest = self.tmp / "workload.json"
        binary = b"fictional test program"
        self.manifest.write_text(json.dumps({
            "command": {"argv": ["example"], "binary_sha256": hashlib.sha256(binary).hexdigest(), "input_files": []},
            "platform": {"threads": 1},
            "roi": {"absolute_start_inst": 700, "instructions": 1000, "counting_convention": "synthetic"},
        }), encoding="utf-8")

    def cli(self, *args, error=None):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/simpoint_tools.py"), *map(str, args)],
                                capture_output=True, text=True)
        if error:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)

    def plan(self, *args):
        return self.cli("plan", "--bbv", ASSETS / "example.bb", "--weights", ASSETS / "example.weights",
                        "--simpoints", ASSETS / "example.simpoints", "--interval", 100, "--roi-start", 700,
                        "--roi-instructions", 1000, "--warmup", 300, "--earliest-restorable-inst", 700, *args)

    def write_run(self, plan, config, cycles):
        path = self.tmp / (config + ".csv")
        plan_hash = hashlib.sha256((self.tmp / "plan.json").read_bytes()).hexdigest()
        rows = [dict(sample_id=s["sample_id"], config_id=config, instructions=s["measure_instructions"],
                     cycles=cycles[s["cluster_label"]], valid="true", warmup_excluded="true",
                     alignment_verified="true", state_verified="true", plan_sha256=plan_hash,
                     workload_sha256=plan["workload_sha256"], start_inst=s["start_inst"]) for s in plan["samples"]]
        with path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, rows[0].keys())
            writer.writeheader()
            writer.writerows(reversed(rows) if config == "B" else rows)
        return path

    def test_pair_and_misbound_receipts(self):
        plan = self.plan("--workload", self.manifest)
        self.assertEqual(plan["samples"][0]["warmup_instructions"], 100)
        plan_path = self.tmp / "plan.json"
        plan_path.write_text(json.dumps(plan), encoding="utf-8")
        a = self.write_run(plan, "A", [100, 200, 400])
        b = self.write_run(plan, "B", [150, 100, 200])
        args = ("compare", "--plan", plan_path, "--baseline-id", "A", "--baseline", a,
                "--candidate-id", "B", "--candidate", b)
        report = self.cli(*args)
        self.assertAlmostEqual(report["full_roi_cycle_reduction_pct"], 12.5)
        self.assertEqual(report["validation"]["status"], "no_full_roi_reference")
        check = self.cli(*args, "--reference-baseline-cpi", 1.6, "--reference-candidate-cpi", 1.28)["validation"]
        self.assertAlmostEqual(check["reduction_error_pp"], -7.5)
        original = b.read_text(encoding="utf-8")
        for old, new, err in ((plan["workload_sha256"], "0"*64, "workload SHA-256"),
                              (hashlib.sha256(plan_path.read_bytes()).hexdigest(), "1"*64, "plan SHA-256"),
                              (",800\n", ",801\n", "observed measurement start")):
            self.assertIn(old, original)
            b.write_text(original.replace(old, new), encoding="utf-8")
            self.cli(*args, error=err)

    def test_legacy_and_partial_coverage(self):
        path = self.tmp / "plan.json"
        path.write_text(json.dumps(self.plan()), encoding="utf-8")
        report = self.cli("aggregate", "--plan", path, "--config-id", "synthetic-example",
                          "--measurements", ASSETS / "example.measurements.csv")
        self.assertEqual(report["measurement_binding"], "legacy_unbound")
        self.assertAlmostEqual(report["full_roi_cpi_estimate"], 1.6)
        p = self.plan("--workload", self.manifest, "--coverage", 0.5)
        path.write_text(json.dumps(p), encoding="utf-8")
        a = self.write_run(p, "A", [100, 200, 400])
        b = self.write_run(p, "B", [150, 100, 200])
        paired = self.cli("compare", "--plan", path, "--baseline-id", "A", "--baseline", a,
                          "--candidate-id", "B", "--candidate", b)
        self.assertIsNone(paired["full_roi_cycle_reduction_pct"])
        self.assertAlmostEqual(paired["represented_cycle_reduction_pct"], -50)

    def test_omitted_one_instruction_tail(self):
        interval = 10**15
        for filename, content in (("bbv", f"T:1:{interval}\n"), ("points", "0 0\n"), ("weights", "1 0\n")):
            (self.tmp / filename).write_text(content, encoding="utf-8")
        p = self.cli("plan", "--bbv", self.tmp / "bbv", "--simpoints", self.tmp / "points",
                     "--weights", self.tmp / "weights", "--interval", interval, "--roi-instructions",
                     interval + 1, "--warmup", 0, "--tail-policy", "omit")
        self.assertEqual(p["omitted_instruction_fraction"], 1/(interval+1))
        plan = self.tmp / "plan.json"
        plan.write_text(json.dumps(p), encoding="utf-8")
        csv_path = self.tmp / "result.csv"
        header = (ASSETS / "example.measurements.csv").read_text(encoding="utf-8").splitlines()[0]
        csv_path.write_text(header + f"\ncluster-0,A,{interval},{interval},true,true,true,true\n", encoding="utf-8")
        result = self.cli("aggregate", "--plan", plan, "--config-id", "A", "--measurements", csv_path)
        self.assertEqual(result["scope"], "represented_regions_only")
        self.assertIsNone(result["full_roi_cpi_estimate"])

    def test_decimal_coverage_boundaries(self):
        for coverage, count in (("5e-13", 1), ("0.6", 1), ("0.6000000000005", 2), ("0.9", 2), ("1", 3)):
            with self.subTest(coverage=coverage):
                self.assertEqual(len(self.plan("--coverage", coverage)["samples"]), count)


if __name__ == "__main__":
    unittest.main()
