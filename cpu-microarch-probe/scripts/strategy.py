#!/usr/bin/env python3
"""Collect paired direction, target, translation and frontend probes on native Linux."""
import argparse
import hashlib
import json
import os
import platform
import random
import re
import subprocess
import sys
import time
from pathlib import Path

from strategy_asm import cases, generate
from strategy_score import branch_residual, score

HERE = Path(__file__).resolve().parent
KINDS = ("direction", "indirect", "tlb", "fetch", "ras")
CPU = Path("/sys/devices/system/cpu")
PMU = Path("/sys/bus/event_source/devices")


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def dump(p, obj):
    with p.open("x", encoding="utf8") as out:
        json.dump(obj, out, indent=2, allow_nan=False)
        out.write("\n")


def cpulist(s):
    cpus = set()
    for part in s.strip().split(","):
        x = list(map(int, part.split("-")))
        cpus.update(range(x[0], x[-1] + 1))
    return cpus


def events(isa, cpu, kind):
    pairs = {"cycles": (0, 0), "inst": (0, 1)}
    source = "Linux generic perf"
    if isa == "aarch64":
        fields = ["br_retired", "br_mis_pred_retired", "stall_frontend", "l1i_cache_refill"]
        if kind == "fetch":
            fields = ["br_mis_pred_retired", "l1i_cache_refill", "l1i_tlb_refill", "stall_frontend"]
        if kind == "tlb":
            fields = ["l1d_tlb_refill", "l2d_tlb_refill", "dtlb_walk", "l1d_cache_refill"]
        for pmu in sorted(PMU.glob("armv8_pmuv3*")):
            if (pmu / "cpus").exists() and cpu not in cpulist((pmu / "cpus").read_text()):
                continue
            source = str(pmu)
            for name in fields:
                path = pmu / "events" / name
                if path.exists():
                    match = re.fullmatch(r"event=(0x[0-9a-fA-F]+|\d+)", path.read_text().strip())
                    if match:
                        pairs[name] = (int((pmu / "type").read_text()), int(match[1], 0))
            break
    if kind == "tlb" and len(pairs) == 2:
        # Linux PERF_TYPE_HW_CACHE. These may be unavailable or count completed walks.
        pairs.update(dtlb_read_miss=(3, 3 | (1 << 16)), l1d_read_miss=(3, 1 << 16))
    if kind != "tlb" and "br_mis_pred_retired" not in pairs:
        pairs.update(branch_misses=(0, 5))
        if "br_retired" not in pairs:
            pairs.update(branches=(0, 4))
    return pairs, source


def topology(cpu):
    p = CPU / f"cpu{cpu}"
    threads = cpulist((p / "topology/thread_siblings_list").read_text())
    shared = set()
    for i in (p / "cache").glob("index*"):
        if (i / "level").read_text().strip() == "3":
            shared |= cpulist((i / "shared_cpu_list").read_text())

    def get(path):
        return path.read_text().strip() if path.exists() else None

    data_lines = sorted(
        {
            int((i / "coherency_line_size").read_text())
            for i in (p / "cache").glob("index*")
            if get(i / "level") == "1" and get(i / "type") in ("Data", "Unified")
        }
    )
    thp = get(Path("/sys/kernel/mm/transparent_hugepage/hpage_pmd_size"))
    return dict(
        cpu=cpu,
        siblings=sorted(threads - {cpu}),
        shared=sorted(shared - threads),
        data_lines=data_lines,
        thp_size=int(thp) if thp else None,
        midr=get(p / "regs/identification/midr_el1"),
        nodes=[i.name for i in p.glob("node*")],
        page_size=os.sysconf("SC_PAGE_SIZE"),
        kernel=platform.release(),
        host=platform.node(),
    )


def snapshot(topo):
    ids = set(topo["siblings"] + topo["shared"])
    times = {}
    path = Path("/proc/schedstat")
    if path.exists():
        for line in path.read_text().splitlines():
            z = line.split()
            if len(z) >= 10 and z[0].startswith("cpu") and z[0][3:].isdigit():
                i = int(z[0][3:])
                if i in ids:
                    times[i] = int(z[7])
    freq = CPU / f"cpu{topo['cpu']}/cpufreq/scaling_cur_freq"
    return times, int(freq.read_text()) if freq.exists() else None


def changes(ids, before, after):
    if not all(i in before and i in after and after[i] >= before[i] for i in ids):
        return None
    return sum(after[i] - before[i] for i in ids)


def flags(row, cpu, require_pmu):
    why = [key for key in ("faults", "switches", "sibling_ns") if row[key]]
    if row["cpu"] != [cpu, cpu]:
        raise ValueError("CPU migration")
    if any(row["errno"]) and require_pmu:
        raise RuntimeError(f"perf_event_open errors: {row['errno']}")
    if require_pmu and (
        not row["running"]
        or row["running"] != row["enabled"]
        or any(v is None for v in row["events"].values())
    ):
        why.append("pmu")
    a, b = row["khz"]
    if a and b and abs(b / a - 1) > 0.02:
        why.append("frequency")
    return why


def run(args, kind, out, topo):
    isa = platform.machine()
    if kind == "tlb" and topo["page_size"] != 4096:
        raise ValueError("translation layouts currently require 4 KiB base pages")
    if kind == "tlb" and topo["data_lines"] != [64]:
        raise ValueError("translation layouts need confirmed 64 B L1D lines")
    if kind == "tlb" and not args.base_only and topo["thp_size"] != 2097152:
        raise ValueError("2 MiB THP unconfirmed, run with --base-only")
    cells = cases(kind, args)
    out.mkdir()
    kernels = generate(out, isa, kind, cells)
    cc = os.environ.get("CC", "cc")
    cmd = [
        cc,
        "-O2",
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-fno-pie",
        "-no-pie",
        "-I",
        str(out),
        str(HERE / "strategy_measure.c"),
        "kernel.S",
        "-o",
        "probe",
    ]
    subprocess.run(cmd, cwd=out, check=True)
    nm = subprocess.check_output(["nm", "-n", "probe"], cwd=out, text=True)
    syms = {
        s[2]: int(s[0], 16)
        for line in nm.splitlines()
        if len(s := line.split()) == 3 and s[2].startswith("stim_")
    }
    if not all(f in syms and f + "_body" in syms for f in kernels):
        raise RuntimeError("missing assembly symbols")
    if kind in ("fetch", "ras"):
        for cell in cells:
            prefix = f"stim_{cell['id']}_"
            base = syms[prefix + "body"]
            end = syms[prefix + ("end" if kind == "fetch" else "leaf")]
            if end - base != cell["sites"] * cell["stride"] or (
                kind == "fetch" and base % 4096 != cell["offset"]
            ):
                raise RuntimeError("linked layout differs from request")
    events_map, source = events(isa, args.cpu, kind)
    limit = args.max_branch_overhead if kind in ("direction", "indirect", "ras") else None
    if limit is not None and ("br_retired" not in events_map or not args.require_pmu):
        raise ValueError("branch count guard needs BR_RETIRED and --require-pmu")
    binary = out / "probe"
    argv = [str(binary)] + ["%d:%d" % v for v in events_map.values()]
    manifest = dict(
        kind=kind,
        isa=isa,
        topology=topo,
        compiler=subprocess.check_output([cc, "--version"], text=True).splitlines()[0],
        command=cmd,
        argv=argv,
        events=events_map,
        source=source,
        addresses=syms,
        cases=cells,
        trials=args.trials,
        warm=args.warm,
        seed=args.seed,
        require_pmu=args.require_pmu,
        branch_overhead_limit=limit,
        quiet_l3=args.quiet_l3,
        controller_cpu=args.controller_cpu,
        options={k: v for k, v in vars(args).items() if k != "out"},
        sha256={
            p.name: sha(p)
            for p in [
                binary,
                out / "strategy_table.h",
                out / "kernel.S",
                *sorted(HERE.glob("strategy*.*")),
            ]
            if p.is_file()
        },
    )
    dump(out / "manifest.json", manifest)
    rng = random.Random(args.seed)
    proc = subprocess.Popen(
        argv,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        cwd=out,
        preexec_fn=lambda: os.sched_setaffinity(0, {args.cpu}),
    )
    try:
        assert proc.stdin and proc.stdout
        with (out / "samples.jsonl").open("x") as samples:
            for trial in range(args.trials):
                seed = (args.seed + 104729 * trial) % (2**32) or 1
                order = list(range(len(cells)))
                rng.shuffle(order)
                rejected = 0
                for idx in order:
                    c = cells[idx]
                    request = [
                        c["id"],
                        c["mode"],
                        c["sites"],
                        c["period"],
                        c["choices"],
                        c["work"],
                        args.warm,
                        seed,
                    ]
                    for attempt in range(args.retries + 1):
                        started = time.monotonic_ns()
                        before, f1 = snapshot(topo)
                        print(*request, file=proc.stdin, flush=True)
                        line = proc.stdout.readline()
                        if not line:
                            raise RuntimeError(f"probe exited {proc.wait()}, input {request}")
                        after, f2 = snapshot(topo)
                        row = json.loads(line)
                        row.update(
                            index=idx,
                            trial=trial,
                            attempt=attempt,
                            seed=seed,
                            khz=[f1, f2],
                            envelope_ns=time.monotonic_ns() - started,
                            sibling_ns=changes(topo["siblings"], before, after),
                            shared_ns=changes(topo["shared"], before, after),
                        )
                        if row.get("unsupported"):
                            row["rejected"] = []
                        else:
                            row["events"] = dict(zip(events_map, row["events"], strict=True))
                            row["rejected"] = flags(row, args.cpu, args.require_pmu)
                            if limit is not None and not row["rejected"]:
                                if not 0 <= branch_residual(kind, c, row) <= limit:
                                    row["rejected"].append("branch_count")
                            if args.quiet_l3 and (row["sibling_ns"] != 0 or row["shared_ns"] != 0):
                                row["rejected"].append("quiet_l3")
                        print(json.dumps(row), file=samples, flush=True)
                        if not row["rejected"]:
                            break
                        rejected += 1
                        time.sleep(min(0.01 * (attempt + 1), 0.2))
                    else:
                        raise RuntimeError(f"no clean window for {c}: {row['rejected']}")
                print(kind, trial + 1, len(order), "rejected", rejected, flush=True)
    finally:
        proc.stdin.close()
        if proc.wait():
            print("measurement process failed", file=sys.stderr)
    result = score(out)
    dump(out / "score.json", result)
    return result["summary"]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cpu", required=True, type=int)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--tests", default=",".join(KINDS))
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--seed", type=int, default=951216)
    ap.add_argument("--warm", type=int, default=2)
    ap.add_argument("--work", type=int, default=262144)
    ap.add_argument("--max-pattern", type=int, default=65536)
    ap.add_argument("--sites")
    ap.add_argument("--periods")
    ap.add_argument("--targets")
    ap.add_argument(
        "--branch-offset", type=int, default=0, help="displace direction and indirect loops by bytes"
    )
    ap.add_argument(
        "--cycle-only",
        action="store_true",
        help="allow non-power-of-two target counts, fixed and round-robin only",
    )
    ap.add_argument("--pages")
    ap.add_argument("--strides")
    ap.add_argument("--offsets", default="0,64")
    ap.add_argument("--depths")
    ap.add_argument("--call-strides")
    ap.add_argument("--base-only", action="store_true", help="skip THP and split-THP controls")
    ap.add_argument(
        "--pte-groups",
        action="store_true",
        help="compare permission runs on the same private split THP buffer",
    )
    ap.add_argument("--indirect-period", type=int, default=4096)
    ap.add_argument("--retries", type=int, default=20)
    ap.add_argument("--require-pmu", action="store_true")
    ap.add_argument(
        "--max-branch-overhead", type=int, help="bound BR_RETIRED outside direction/indirect/RAS loops"
    )
    ap.add_argument("--controller-cpu", type=int, help="pin the Python driver outside the measured core")
    ap.add_argument(
        "--quiet-l3", action="store_true", help="require zero recorded peer CPU runtime in this L3"
    )
    args = ap.parse_args()
    kinds = args.tests.split(",")
    if args.max_branch_overhead is not None and args.max_branch_overhead < 0:
        ap.error("branch overhead limit must be nonnegative")
    if not 0 <= args.branch_offset < 4096 or args.branch_offset % 4:
        ap.error("--branch-offset must be a multiple of 4 in [0,4096)")
    if not set(kinds) <= set(KINDS) or len(set(kinds)) != len(kinds):
        ap.error("choose a comma-separated subset of " + ",".join(KINDS))
    if sys.platform != "linux" or platform.machine() not in ("aarch64", "x86_64"):
        ap.error("requires native AArch64 or x86-64 Linux")
    if args.cpu not in os.sched_getaffinity(0):
        ap.error("CPU outside allowed affinity")
    if args.trials < 3 or min(args.work, args.warm, args.indirect_period) < 1 or args.retries < 0:
        ap.error("need at least three trials, positive work, period and warmup")
    if not 1 <= args.seed < 2**32 or args.warm >= 2**32:
        ap.error("seed and warmup must fit in nonzero uint32")
    root = args.out.resolve()
    root.mkdir(parents=True, exist_ok=False)
    topo = topology(args.cpu)
    if args.controller_cpu is not None:
        forbidden = {args.cpu, *topo["siblings"]}
        if args.quiet_l3:
            forbidden.update(topo["shared"])
        if args.controller_cpu in forbidden or args.controller_cpu not in os.sched_getaffinity(0):
            ap.error("controller must be on a different allowed core, outside L3 in quiet mode")
        os.sched_setaffinity(0, {args.controller_cpu})
    if args.quiet_l3:
        observed, _ = snapshot(topo)
        if not topo["shared"] or not set(topo["shared"] + topo["siblings"]) <= observed.keys():
            ap.error("quiet mode needs L3 peers and /proc/schedstat for the full group")
    result = {}
    failures = {}
    for kind in kinds:
        try:
            result[kind] = run(args, kind, root / kind, topo)
        except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError) as exc:
            failures[kind] = str(exc)
            print(f"{kind}: {exc}", file=sys.stderr)
        # Retain completed sweeps even if the next layout is unsupported.
        checkpoint = root / "progress.json"
        checkpoint.write_text(json.dumps({"completed": result, "failures": failures},
                                         indent=2, allow_nan=False), encoding="utf-8")
    dump(root / "summary.json", result)
    if failures:
        dump(root / "failures.json", failures)
        sys.exit("Incomplete strategy sweeps: " + ", ".join(failures))


if __name__ == "__main__":
    main()
