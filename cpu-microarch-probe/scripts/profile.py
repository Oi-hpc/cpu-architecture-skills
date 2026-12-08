#!/usr/bin/env python3
"""Collect a native Linux core profile from the skill's independent probes."""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from platform_info import inventory
from probe import positive

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--peer", type=int, help="optional second CPU for handoff and sharing")
    parser.add_argument("--out", type=Path, required=True, help="a new directory")
    parser.add_argument("--trials", type=positive, default=5)
    parser.add_argument("--extended", action="store_true",
                        help="also measure BTB, branch history/layout, matched RAS, ROB and topology matrix")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("this combined profile requires native Linux")
    if args.extended and args.trials < 3:
        parser.error("extended inference needs at least three trials")
    cpus = os.sched_getaffinity(0)
    cpu = min(cpus) if args.cpu is None else args.cpu
    if cpu not in cpus or (args.peer is not None and (args.peer not in cpus or args.peer == cpu)):
        parser.error("choose distinct CPUs from the process affinity mask")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "inventory.json").write_text(json.dumps(inventory(), indent=2))
    jobs = {"prf": [], "cache": ["--sizes-kib", "8,32,128,512,2048,8192,65536"],
            "branch": [], "returns": [], "forward": [], "fma": []}
    if args.peer is not None:
        for name in ("handoff", "sharing", "batch"):
            jobs[name] = ["--peer", str(args.peer)]
    dedicated = {"prf": "prf.py"}
    if args.extended:
        dedicated.update(btb="btb.py", history="history.py", ras="ras.py", rob="rob.py",
                         handoff_matrix="handoff_matrix.py")
        for name in dedicated:
            jobs.setdefault(name, [])
    result = {"cpu": cpu, "peer": args.peer, "inventory": "inventory.json", "probes": {}}
    failed = []
    for name, extra in jobs.items():
        dest = out / (name if name in dedicated else name + ".json")
        entry = [str(HERE / dedicated[name])] if name in dedicated else [str(HERE / "probe.py"), name]
        cmd = [sys.executable, "-B", *entry, "--cpu", str(cpu), "--trials", str(args.trials), "--out", str(dest), *extra]
        print("Running", name, flush=True)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode:
            item = {"status": "unavailable", "reason": proc.stderr.strip()}
            failed.append(name)
        elif name == "prf":
            data = json.loads((dest / "score.json").read_text())
            item = {"status": "measured", "source": "prf/score.json", "effective_register_writes": data["inference"],
                    "unit": data["unit"], "slow_hot_baseline_ratio": data["slow_hot_baseline_ratio"]}
        elif name in dedicated:
            data = json.loads((dest / "score.json").read_text())
            fields = {"btb": ("effective_capacity_candidates", "physical_ways"),
                      "history": ("ranges", "retired_work_checked", "windows"),
                      "ras": ("status", "effective_return_transition", "observable_transitions"),
                      "rob": ("pairs", "instructions_consistent"),
                      "handoff_matrix": ("classes",)}
            item = {"status": "measured", "source": name + "/score.json",
                    "findings": {k:data[k] for k in fields[name]}}
        else:
            data = json.loads(dest.read_text())
            item = {"status": "measured", "source": dest.name, "unit": data["unit"], "cases": data["summary"]}
        result["probes"][name] = item
        (out / "profile.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    if failed:
        sys.exit("Partial profile; see profile.json for " + ", ".join(failed))


if __name__ == "__main__":
    main()
