"""Synthetic CLI regression for paired finite-population estimates."""
import csv
import json
import math
from pathlib import Path
import statistics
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
        self.frame = self.tmp / "frame.json"
        self.frame.write_bytes((ASSETS / "frame.synthetic.json").read_bytes())

    def cli(self, *args, error=None):
        proc = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/livesim_tools.py"), *map(str, args)],
                              capture_output=True, text=True)
        if error:
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(error, proc.stderr)
        else:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return json.loads(proc.stdout)

    def run_config(self, config, count, seed=7):
        plan = self.cli("plan", "--frame", self.frame, "--seed", seed, "--config-id", config,
                        "--per-stratum", count, "--bind-results")
        path = self.tmp / (config + ".json")
        path.write_text(json.dumps(plan), encoding="utf-8")
        csv_path = self.tmp / (config + ".csv")
        rows = []
        for sample in plan["samples"]:
            i = int(sample["checkpoint_id"][2:])
            cycles = 2000 + 40 * i if config == "A" else 1000 + 60 * i
            rows.append(dict(checkpoint_id=sample["checkpoint_id"], stratum=sample["stratum"], config_id=config,
                             workload_fingerprint=plan["workload_fingerprint"], start_inst=sample["start_inst"],
                             instructions=1000, cycles=cycles, warmup_excluded="true", status="ok",
                             plan_sha256=plan["plan_sha256"]))
        with csv_path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, rows[0].keys())
            writer.writeheader()
            writer.writerows(reversed(rows) if config == "B" else rows)
        return path, csv_path, rows

    def compare(self, a, b, **kwargs):
        return self.cli("compare", "--frame", self.frame, "--baseline-plan", a[0], "--candidate-plan", b[0],
                        "--baseline-results", a[1], "--candidate-results", b[1], **kwargs)

    def test_census_old_report_and_missing_pair(self):
        p = self.cli("plan", "--frame", self.frame, "--seed", 7, "--config-id", "synthetic-config-v1",
                     "--per-stratum", 4)
        old = self.tmp / "legacy.json"
        old.write_text(json.dumps(p), encoding="utf-8")
        self.assertAlmostEqual(self.cli("report", "--frame", self.frame, "--plan", old,
                               "--results", ASSETS / "results.synthetic.csv")["estimate_cpi"], 1.9)
        a, b = self.run_config("A", 4), self.run_config("B", 4)
        report = self.compare(a, b)
        self.assertEqual(report["delta_cpi_interval_status"], "exact_candidate_frame_census")
        self.assertAlmostEqual(report["cycle_reduction_pct"], 100 * (1 - 1210/2140))
        lines = b[1].read_text(encoding="utf-8").splitlines(keepends=True)
        b[1].write_text("".join(lines[:-1]), encoding="utf-8")
        incomplete = self.compare(a, b)
        self.assertEqual(incomplete["successful_pairs"], 7)
        self.assertIsNone(incomplete["cycle_reduction_pct"])
        b[1].write_text("".join(lines).replace(b[2][0]["plan_sha256"], "0"*64), encoding="utf-8")
        self.compare(a, b, error="measurement plan hash")

    def test_paired_variance_and_changed_selection(self):
        frame = json.loads(self.frame.read_text(encoding="utf-8"))
        frame["roi"]["end_inst"] = 40000
        frame["strata"] = [{"id":"A", "weight":1.0}]
        frame["candidates"] = [dict(checkpoint_id=f"cp{i}", stratum="A", start_inst=i*1000,
                                    checkpoint_start_inst=i*1000, checkpoint_path=f"synthetic://cp{i}") for i in range(40)]
        self.frame.write_text(json.dumps(frame), encoding="utf-8")
        a, b = self.run_config("A", 30), self.run_config("B", 30)
        report = self.compare(a, b)
        diff = [(-1000 + 20*int(r["checkpoint_id"][2:]))/1000 for r in a[2]]
        expected_se = math.sqrt((1-30/40)*statistics.variance(diff)/30)
        self.assertAlmostEqual(report["delta_cpi_interval"]["sampling_standard_error"], expected_se)
        self.assertAlmostEqual(report["delta_cpi_candidate_minus_baseline"], statistics.mean(diff))
        self.compare(a, self.run_config("B", 30, seed=8), error="different checkpoint IDs")
        a, b = self.run_config("A", 3), self.run_config("B", 3)
        self.assertEqual(self.compare(a,b)["delta_cpi_interval_status"], "not_available")


if __name__ == "__main__":
    unittest.main()
