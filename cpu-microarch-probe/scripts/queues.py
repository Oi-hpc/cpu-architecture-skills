"""Run AArch64 queue pressure sweeps. Use numactl to bind memory and two CPUs."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import re
import subprocess

from contrast import busy, domains, events, idle, sched
from queues_asm import emit, LIMITS, DEFAULT_VARIANTS, MIXES

D = Path(__file__).resolve().parent
GRID = "0,8,16,24,32,40,48,56,64,72,80,88,96,104,112,120,128,144,160,176,192,208,224,240,256,288,320,352,368,376,384,392,400,416,448,480"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def measure(proc, idx, case, steps, pmu, cpu, sib, group):
    proc.stdin.write(f"{idx} {steps}\n")
    proc.stdin.flush()
    if proc.stdout.readline().strip() != "ready":
        raise RuntimeError("worker failed before measurement")
    a = sched()
    proc.stdin.write("1\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    b = sched()
    fields = [
        "start",
        "end",
        "faults",
        "cs",
        "ns",
        "digest",
        "enabled",
        "running",
        "cycles",
        "inst",
        *pmu,
    ]
    row = dict(zip(fields, map(int, line.split()), strict=True))
    row.update(
        sibling_ns=busy(a, b, sib),
        other_ns=busy(a, b, group - sib - {cpu}),
        steps=steps,
        overhead=row["inst"] - steps * case["trip"],
    )
    failures = []
    if row["start"] != cpu or row["end"] != cpu:
        failures.append("migration")
    if row["cs"] or row["faults"]:
        failures.append("preemption")
    if not row["cycles"] or row["enabled"] != row["running"] or not row["running"]:
        failures.append("PMU")
    if row["sibling_ns"]:
        failures.append("SMT")
    if row["other_ns"] > max(120000, row["ns"] // 5):
        failures.append("LLC")
    if not 0 <= row["overhead"] <= 256:
        failures.append("work")
    row["invalid"] = failures
    return row


def collect(args, plan, group, sib):
    out = args.out
    rng = random.Random(args.seed)
    raw = (out / "raw.jsonl").open("x", buffering=1)
    for kind, size in [("hot", 8), ("slow", args.size)]:
        cmd = [
            "taskset",
            "-c",
            str(args.cpu),
            str(out.resolve() / "worker"),
            str(size),
            str(args.seed),
            *plan["pmu"].values(),
        ]
        with subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        ) as proc:
            # Force allocation before reading numa_maps. This also faults in the timer.
            measure(proc, 0, plan["cases"][0], 512, plan["pmu"], args.cpu, sib, group)
            maps = [
                s
                for s in Path(f"/proc/{proc.pid}/numa_maps").read_text().splitlines()
                if "anon=" in s
            ]
            (out / (kind + ".maps")).write_text("\n".join(maps) + "\n")
            nodes = {int(n) for s in maps for n in re.findall(r"\bN(\d+)=", s)}
            if nodes != {args.node} or not all(
                f"kernelpagesize_kB={os.sysconf('SC_PAGE_SIZE')//1024}" in s for s in maps
            ):
                raise ValueError(f"unexpected placement or page size: {nodes}")
            for trial in range(args.trials):
                quiet = idle(args.cpu, group, sib, args.timeout)
                order = list(enumerate(plan["cases"]))
                rng.shuffle(order)
                streak = 0
                for idx, case in order:
                    g = case["gap"]
                    count = 192000 // (g * case["unroll"]) if case["unroll"] else args.steps
                    for attempt in range(4):
                        row = measure(proc, idx, case, count, plan["pmu"], args.cpu, sib, group)
                        row.update(kind=kind, idx=idx, trial=trial, attempt=attempt, quiet=quiet)
                        raw.write(json.dumps(row) + "\n")
                        if not row["invalid"]:
                            streak = 0
                            break
                        if "work" in row["invalid"] and "PMU" not in row["invalid"]:
                            raise RuntimeError(f"retirement check failed {case} {row}")
                        streak += 1
                        if streak >= 3:
                            # Sustained contention is unlikely to disappear within one more ROI.
                            quiet = idle(args.cpu, group, sib, args.timeout)
                            streak = 0
                print(kind, trial + 1, len(order), flush=True)
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("worker exited abnormally")
    raw.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cpu", type=int, required=True)
    p.add_argument("--control", type=int, required=True, help="controller outside measured LLC")
    p.add_argument("--node", type=int, default=0)
    p.add_argument("--seed", type=int, default=8186)
    p.add_argument("--trials", type=int, default=7)
    p.add_argument("--steps", type=int, default=4096)
    p.add_argument("--size", type=int, default=131072, help="slow working set in KiB")
    p.add_argument("--timeout", type=float, default=120)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--gaps", default=GRID)
    p.add_argument("--variants", default=",".join(DEFAULT_VARIANTS))
    p.add_argument("--no-mlp", action="store_true")
    p.add_argument("--asmgen", type=Path, help="optional pinned team and author export directories")
    args = p.parse_args()
    if platform.machine() != "aarch64" or platform.system() != "Linux":
        p.error("requires Linux AArch64")
    gaps = sorted(set(map(int, args.gaps.split(","))))
    names = args.variants.split(",")
    if (
        gaps[0] != 0
        or gaps[-1] > 480
        or len(names) != len(set(names))
        or set(names) - LIMITS.keys()
    ):
        p.error("use distinct known variants and gaps from 0 to 480 including zero")
    if not (
        0 < args.seed < 2**32
        and 4096 <= args.size <= 1048576
        and 256 <= args.steps <= 1000000
        and args.trials >= 3
    ):
        p.error("check seed/size/steps/trials")
    if any("p" in MIXES.get(n,"") for n in names):
        from ctypes import CDLL, c_ulong
        aux = CDLL(None).getauxval
        aux.restype = c_ulong
        if not aux(16) & (1 << 22):
            p.error("predicate variants require SVE")
    sib, group = domains(args.cpu)
    if args.control in group or not {args.control, args.cpu} <= os.sched_getaffinity(0):
        p.error("require both CPUs allowed and control outside measured LLC")
    out = args.out
    out.mkdir(parents=True)
    pmu = events("cache")
    cases = emit(out, gaps, names, not args.no_mlp, args.asmgen)
    cc = [
        "gcc",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-fno-pie",
        "-no-pie",
        "-I",
        str(out),
        str(D / "queues.c"),
        str(out / "kernels.S"),
        "-o",
        str(out / "worker"),
    ]
    subprocess.run(cc, check=True)
    with (out / "disassembly").open("x") as f:
        subprocess.run(["objdump", "-d", str(out / "worker")], check=True, stdout=f)
    plan = dict(
        cases=cases,
        pmu=pmu,
        options=vars(args),
        system=[platform.system(), None, platform.release(), None, platform.machine()],
        page_size=os.sysconf("SC_PAGE_SIZE"),
        cc=cc,
        compiler=subprocess.check_output(["gcc", "-dumpfullversion"], text=True).strip(),
        siblings=sorted(sib),
        llc=sorted(group),
        sha256={
            p.name: sha(p)
            for p in [D / x for x in ("queues.c", "queues.py", "queues_asm.py", "contrast.py")]
            + [out / x for x in ("worker", "cases.h", "kernels.S", "disassembly")]
        },
    )
    (out / "plan.json").write_text(json.dumps(plan, default=str, indent=2) + "\n")
    os.sched_setaffinity(0, {args.control})
    collect(args, plan, group, sib)
    from queues_score import score

    result = score(out)
    if result["sparse"]:
        raise SystemExit("Incomplete pairs. See score.json and repeat on an idle core.")


if __name__ == "__main__":
    main()
