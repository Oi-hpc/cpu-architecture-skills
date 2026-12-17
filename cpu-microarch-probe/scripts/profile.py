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


def strategy_result(dest, reason=""):
    summary = dest / "summary.json"
    if not summary.exists():
        return {"status": "unavailable", "reason": reason or "missing strategy summary"}
    data = json.loads(summary.read_bytes())
    missing = sum(s["unavailable"] for s in data.values())
    failures = dest / "failures.json"
    issues = json.loads(failures.read_bytes()) if failures.exists() else {}
    return {"status": ("unavailable" if not data else
                       "partial" if reason or missing or issues else "measured"),
            "findings": data, "source": "strategy/summary.json",
            "failures": issues, "unavailable_cases": missing, "reason": reason}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--peer", type=int, help="optional second CPU for handoff and sharing")
    parser.add_argument("--out", type=Path, required=True, help="a new directory")
    parser.add_argument("--trials", type=positive, default=5)
    parser.add_argument("--queue-control", type=int, metavar="CPU",
                        help="also run AArch64 queue sweeps with a driver outside the measured LLC")
    parser.add_argument("--queue-node", type=int, default=0, help="expected memory node for queue sweeps")
    parser.add_argument("--extended", action="store_true",
                        help="also measure BTB, branch history/layout, matched RAS, ROB and topology matrix")
    parser.add_argument("--strategies", action="store_true",
                        help="also sweep repeated directions, indirect targets, TLB, fetch and return layouts")
    parser.add_argument("--report", action="store_true", help="also build an offline HTML report in OUT/report")
    parser.add_argument("--name", help="CPU display name for --report")
    parser.add_argument("--base-only", action="store_true", help="omit THP and split controls in --strategies")
    parser.add_argument("--review-peer",type=int,metavar="CPU",help="opt in to AArch64 SMT panels on this sibling")
    parser.add_argument("--review-control",type=int,metavar="CPU",help="review driver outside the shared L3")
    parser.add_argument("--review-node",type=int,metavar="NODE",help="memory node for the SMT review")
    parser.add_argument("--dense-forward",action="store_true",help="include two full 64 by 64 forwarding sweeps")
    args = parser.parse_args()
    if sys.platform != "linux":
        parser.error("this combined profile requires native Linux")
    if args.base_only and not args.strategies:
        parser.error("--base-only requires --strategies")
    review = (args.review_peer, args.review_control, args.review_node)
    if args.dense_forward or any(v is not None for v in review):
        if None in review or args.trials < 3:
            parser.error("review requires --review-peer, --review-control, --review-node and at least 3 trials")
    if (args.extended or args.strategies or args.queue_control is not None) and args.trials < 3:
        parser.error("extended inference needs at least three trials")
    cpus = os.sched_getaffinity(0)
    cpu = min(cpus) if args.cpu is None else args.cpu
    if cpu not in cpus or (args.peer is not None and (args.peer not in cpus or args.peer == cpu)):
        parser.error("choose distinct CPUs from the process affinity mask")
    if args.review_peer is not None:
        from strategy import topology
        t = topology(cpu)
        if (os.uname().machine!="aarch64" or args.review_peer not in t["siblings"] or
            not {args.review_peer,args.review_control}<=cpus or
            args.review_control in [cpu,*t["siblings"],*t["shared"]]):
            parser.error("review needs AArch64, one allowed sibling and an allowed control core outside this L3")
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    (out / "inventory.json").write_text(json.dumps(inventory(), indent=2))
    jobs = {"prf": [], "cache": ["--sizes-kib", "8,32,128,512,2048,8192,65536"],
            "branch": [], "returns": [], "forward": [], "fma": []}
    if args.peer is not None:
        for name in ("handoff", "sharing", "batch"):
            jobs[name] = ["--peer", str(args.peer)]
    dedicated = {"prf": "prf.py"}
    if args.queue_control is not None:
        dedicated["queues"] = "queues.py"
        jobs["queues"] = ["--control", str(args.queue_control), "--node", str(args.queue_node)]
    if args.extended:
        dedicated.update(btb="btb.py", history="history.py", ras="ras.py", rob="rob.py",
                         handoff_matrix="handoff_matrix.py")
        for name in dedicated:
            jobs.setdefault(name, [])
    if args.strategies:
        dedicated["strategy"] = "strategy.py"
        jobs["strategy"] = ["--base-only"] if args.base_only else []
    if args.review_peer is not None:
        dedicated["review"]="review_probe.py"
        jobs["review"]=["--peer",str(args.review_peer),"--control",str(args.review_control),
                        "--node",str(args.review_node),"--panels","rename,frontend,memory,forward"]
        if args.dense_forward:
            jobs["review"].append("--dense")
    result = {"cpu": cpu, "peer": args.peer, "inventory": "inventory.json", "probes": {}}
    failed = []
    for name, extra in jobs.items():
        dest = out / (name if name in dedicated else name + ".json")
        entry = [str(HERE / dedicated[name])] if name in dedicated else [str(HERE / "probe.py"), name]
        cmd = [sys.executable, "-B", *entry, "--cpu", str(cpu), "--trials", str(args.trials), "--out", str(dest), *extra]
        print("Running", name, flush=True)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if name == "strategy":
            reason = (proc.stderr.strip() or f"exit {proc.returncode}") if proc.returncode else ""
            item = strategy_result(dest, reason)
        elif name=="review" and (dest/"score.json").is_file():
            data=json.loads((dest/"score.json").read_bytes())
            item={"status":"partial" if proc.returncode or data["unavailable"] else "measured",
                  "source":"review/score.json","peer":args.review_peer,"unavailable_cases":data["unavailable"]}
        elif proc.returncode:
            item = {"status": "unavailable", "reason": proc.stderr.strip()}
        elif name == "prf":
            data = json.loads((dest / "score.json").read_text())
            item = {"status": "measured", "source": "prf/score.json", "effective_register_writes": data["inference"],
                    "unit": data["unit"], "slow_hot_baseline_ratio": data["slow_hot_baseline_ratio"]}
        elif name in dedicated:
            data = json.loads((dest / "score.json").read_text())
            fields = {"btb": ("effective_capacity_candidates", "physical_ways"),
                      "queues": ("unit", "accepted", "invalid_reasons", "sparse", "steps", "brackets", "mlp"),
                      "history": ("ranges", "retired_work_checked", "windows"),
                      "ras": ("status", "effective_return_transition", "observable_transitions"),
                      "rob": ("pairs", "instructions_consistent"),
                      "handoff_matrix": ("classes",)}
            item = {"status": "measured", "source": name + "/score.json",
                    "findings": {k:data[k] for k in fields[name]}}
            if name == "queues" and data["sparse"]:
                item["status"] = "partial"
        else:
            data = json.loads(dest.read_text())
            item = {"status": "measured", "source": dest.name, "unit": data["unit"], "cases": data["summary"]}
        if item["status"] != "measured":
            failed.append(name)
        result["probes"][name] = item
        result["pending"] = [job for job in jobs if job not in result["probes"]]
        result["complete"] = not (failed or result["pending"])
        (out / "profile.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    if args.report:
        from uarch_profile import adapt
        from uarch_report import render
        render(adapt(out,args.name),out/"report")
    if failed:
        sys.exit("Partial profile; see profile.json for " + ", ".join(failed))


if __name__ == "__main__":
    main()
