"""One chase plus explicitly selected streaming workers. No system changes."""
import argparse
import json
import os
from pathlib import Path
import random
import subprocess
from statistics import median
from contrast import domains, idle, sched, busy


def run():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--cpus", required=True, help="one, two, four or eight disjoint physical CPUs in one LLC"
    )
    ap.add_argument("--control", type=int, required=True)
    ap.add_argument("--trials", type=int, default=7)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    cpus = list(map(int, args.cpus.split(",")))
    sib, llc = domains(cpus[0])
    if (
        len(cpus) not in (1, 2, 4, 8)
        or len(set(cpus)) != len(cpus)
        or args.trials <= 0
        or any(c not in llc or domains(c)[0].intersection(cpus) for c in cpus)
        or args.control in llc
        or not (set(cpus) | {args.control}) <= os.sched_getaffinity(0)
    ):
        ap.error("need distinct physical CPUs, same LLC and a separate controller")
    os.sched_setaffinity(0, {args.control})
    out = args.out
    out.mkdir()
    exe = (out / "load").resolve()
    subprocess.run(
        [
            "gcc",
            "-O3",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pthread",
            Path(__file__).with_suffix(".c"),
            "-o",
            exe,
        ],
        check=True,
    )
    (out / "plan.json").write_text(
        json.dumps(
            dict(
                cpus=cpus,
                llc=sorted(llc),
                bytes_per_worker=32 << 20,
                steps=131072,
                argv=os.sys.argv,
            )
        )
    )
    jobs = [(1, 0)] + [(n, m) for n in (2, 4, 8) if n <= len(cpus) for m in (0, 1)]
    rng = random.Random(8186)
    records = {}
    with (out / "samples.jsonl").open("x", buffering=1) as f:
        for t in range(args.trials):
            rng.shuffle(jobs)
            for n, mode in jobs:
                key = str(n) + ("-write" if mode else "-read")
                samples = records.setdefault(key, [])
                for attempt in range(5):
                    pre = idle(cpus[0], llc, sib, 120)
                    before = sched()
                    ans = subprocess.check_output(
                        [exe, str(mode), *map(str, cpus[:n])], text=True, timeout=10
                    )
                    after = sched()
                    extra = busy(before, after, llc - set(cpus[:n]))
                    tasks = [list(map(int, line.split())) for line in ans.splitlines()]
                    dt = tasks[0][1]
                    valid = (
                        [v[0] for v in tasks] == cpus[:n]
                        and extra < dt * 0.1
                        and all(
                            not (cs or faults) and abs(ns / dt - 1) < 0.02
                            for _, ns, _, cs, faults in tasks
                        )
                        and all(row[2] > 0 for row in tasks[1:])
                    )
                    r = dict(
                        case=key,
                        trial=t,
                        attempt=attempt,
                        preflight=pre,
                        tasks=tasks,
                        ns_load=dt / 131072,
                        GB_s=sum(v[2] for v in tasks) / dt,
                        extra_ns=extra,
                        valid=valid,
                    )
                    print(json.dumps(r), file=f)
                    if valid:
                        samples.append(r)
                        break
    summary = {
        k: dict(
            count=len(v),
            ns_load=median(r["ns_load"] for r in v) if v else None,
            GB_s=median(r["GB_s"] for r in v) if v else None,
        )
        for k, v in records.items()
    }
    print(json.dumps(summary))
    (out / "summary.json").write_text(json.dumps(summary, indent=2))
    if any(len(v) < args.trials for v in records.values()):
        raise SystemExit("incomplete trials")


if __name__ == "__main__":
    run()
