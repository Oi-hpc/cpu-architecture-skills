#!/usr/bin/env python3
"""Collect CPU facts or run one targeted native microbenchmark. Python 3.8+."""

import argparse
import hashlib
import json
import os
import random
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

from platform_info import inventory


HERE = Path(__file__).resolve().parent
UNITS = {"cache": "dependent load", "window": "pair of independent stream loads, including fillers",
         "branch": "tested direction", "returns": "inner call/return pair",
         "handoff": "handoff (round trip divided by two)",
         "sharing": "atomic increment (both threads combined)",
         "batch": "receiver timing window per batch",
         "forward": "store/load pair including rotate, add and amortized loop control",
         "fma": "dependent scalar FP64 fused multiply-add including amortized loop control"}


def positive(value):
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return n


def csv_numbers(value):
    try:
        numbers = list(dict.fromkeys(int(n.strip()) for n in value.split(",")))
    except ValueError:
        raise argparse.ArgumentTypeError("expected comma-separated integers")
    if min(numbers) < 0:
        raise argparse.ArgumentTypeError("expected nonnegative integers")
    return numbers


def arguments():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    for mode in ("inventory", *UNITS):
        p = commands.add_parser(mode)
        p.add_argument("--out", type=Path, help="JSON report (default stdout)")
        if mode == "inventory":
            continue
        p.add_argument("--cpu", type=int, help="logical CPU; on Windows use 64 * group + index")
        p.add_argument("--steps", type=positive, default={"window": 32768, "batch": 1024}.get(mode, 262144))
        p.add_argument("--trials", type=positive, default=5)
        p.add_argument("--seed", type=int, default=17)
        p.add_argument("--timeout", type=positive, default=90, help="seconds per sample")
        p.add_argument("--cxx", help="path or name of a C++17 compiler")
        p.add_argument("--save-binary", type=Path, help="keep the exact executable for disassembly or replay")
        if mode in ("cache", "window"):
            p.add_argument("--sizes-kib", type=csv_numbers, default=[32, 512, 8192] if mode == "cache" else [32, 8192],
                           help="working set in KiB, per stream for window")
            p.add_argument("--stride-bytes", type=positive, help="node spacing, defaults to reported L1D line size")
        if mode == "window":
            p.add_argument("--gaps", type=csv_numbers, default=[0, 32, 64, 128, 192, 256, 384])
        if mode in ("forward", "sharing", "batch"):
            p.add_argument("--line-bytes", dest="stride_bytes", type=positive,
                           help="cache line boundary for the split case, defaults to the observed L1D line")
        if mode == "returns":
            p.add_argument("--depths", type=csv_numbers, default=[4, 8, 16, 24, 32, 48, 64])
        if mode == "batch":
            p.add_argument("--lines", type=csv_numbers, default=[1, 4, 16, 64, 256])
        if mode in ("handoff", "sharing", "batch"):
            p.add_argument("--peer", type=int, required=True)
    return parser.parse_args()


def has_cpu(mask, cpu):
    if cpu is None:
        return True
    if isinstance(mask, list):
        return cpu in mask
    for part in (mask or "").split(","):
        if part:
            ends = [int(x) for x in part.split("-")]
            if ends[0] <= cpu <= ends[-1]:
                return True
    return False


def spacing(facts, cpu, explicit):
    if explicit:
        return explicit, "user-selected node spacing"
    for cache in facts.get("caches", []):
        if (str(cache["level"]) == "1" and cache["kind"] in ("Data", "Unified") and cache.get("line_bytes")
                and has_cpu(cache.get("shared", cache.get("cpus")), cpu)):
            return int(cache["line_bytes"]), "OS-reported L1 data/unified line size"
    value = facts.get("sysctl", {}).get("hw.cachelinesize")
    if value:
        return int(value), "sysctl hw.cachelinesize"
    return 64, "assumed probe spacing; cache line size unverified"


def build(args, work):
    choices = [args.cxx] if args.cxx else [os.environ.get("CXX"), "c++", "g++", "clang++", "cl"]
    compiler = next((shutil.which(x) for x in choices if x and shutil.which(x)), None)
    if not compiler:
        raise ValueError("No C++17 compiler found. Use --cxx or run inventory without a compiler.")
    # Compiler launchers such as ccache select their driver from argv[0].
    compiler = os.path.abspath(compiler)
    env = dict(os.environ)
    env["PATH"] = str(Path(compiler).parent) + os.pathsep + env.get("PATH", "")
    exe = work / ("native.exe" if os.name == "nt" else "native")
    (work / "gaps.inc").write_text("".join("GAP(%d)\n" % g for g in getattr(args, "gaps", [0])), encoding="ascii")
    (work / "depths.inc").write_text("".join("DEPTH(%d)\n" % n for n in getattr(args, "depths", [1])), encoding="ascii")
    msvc = Path(compiler).stem.lower() in ("cl", "clang-cl")
    if msvc and args.mode in ("window", "branch", "returns", "forward", "fma"):
        raise ValueError("This native instruction kernel needs GNU-style assembly. Use g++ or clang++.")
    flags = ["/nologo", "/O2", "/std:c++17", "/EHsc"] if msvc else ["-O2", "-std=c++17", "-pthread"]
    spec = (["/I" + str(work), "/Fe:" + str(exe), str(HERE / "kernels.cpp")] if msvc else
            ["-I", str(work), str(HERE / "kernels.cpp"), "-o", str(exe)])
    p = subprocess.run([compiler, *flags, *spec], cwd=work, env=env, capture_output=True, text=True,
                       errors="replace", timeout=max(args.timeout, 120))
    if p.returncode:
        raise ValueError((p.stderr or p.stdout).strip() or "compiler failed")
    version = subprocess.run([compiler] if msvc else [compiler, "--version"], cwd=work, env=env,
                             capture_output=True, text=True, errors="replace", timeout=15)
    version_lines = [s for s in (version.stdout + version.stderr).splitlines() if s.strip()]
    build_info = {"compiler": compiler, "version": version_lines[0] if version_lines else None, "flags": flags,
                  "sha256": hashlib.sha256(exe.read_bytes()).hexdigest(), "sources": {}}
    for path in (HERE / "kernels.cpp", HERE / "isa_kernels.hpp", HERE / "forward_kernels.hpp", HERE / "fma_kernels.hpp",
                 work / "gaps.inc", work / "depths.inc"):
        build_info["sources"][path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    if args.save_binary:
        shutil.copyfile(exe, args.save_binary)
        args.save_binary.chmod(args.save_binary.stat().st_mode | 0o100)
    return exe, env, build_info


def experiment(args, facts):
    allowed = facts.get("allowed_cpus")
    cpu = args.cpu if args.cpu is not None else (min(allowed) if allowed else None)
    peer = getattr(args, "peer", None)
    if any(c < 0 or (allowed is not None and c not in allowed) for c in (cpu, peer) if c is not None):
        raise ValueError("requested CPU is outside the discovered affinity mask")
    if args.mode in ("handoff", "sharing", "batch") and (args.cpu is None or cpu == peer):
        raise ValueError("choose --cpu and --peer on two distinct available logical CPUs")
    if cpu is not None and facts["os"] not in ("Windows", "Linux"):
        raise ValueError("strict logical CPU pinning is unavailable here; run single-thread probes without --cpu")
    if args.steps > 1000000000 or any(g > 4096 for g in getattr(args, "gaps", [])):
        raise ValueError("per-run limit is one billion steps and 4096 statically unrolled fillers per gap")
    if any(not 1 <= depth <= 128 for depth in getattr(args, "depths", [])):
        raise ValueError("choose call depths between 1 and 128 for this generated kernel")
    stride, stride_source = spacing(facts, cpu, getattr(args, "stride_bytes", None))
    if args.mode in ("sharing", "batch"):
        if stride_source.startswith("assumed") or stride < 32 or stride > 256 or stride & (stride - 1):
            raise ValueError("supply a verified power-of-two --line-bytes from 32 to 256")
        if any(not 1 <= n <= 65536 for n in getattr(args, "lines", [])):
            raise ValueError("choose 1 to 65536 lines per batch")
    if args.mode == "forward" and (stride < 32 or stride > 4096 or stride & (stride - 1)):
        raise ValueError("choose a power-of-two line size from 32 to 4096")
    sizes = getattr(args, "sizes_kib", [0])
    if args.mode in ("cache", "window"):
        if stride < facts["pointer_bits"] // 8 or stride & (stride - 1):
            raise ValueError("use a power-of-two stride at least as large as a pointer")
        if any(size * 1024 < 2 * stride or size * 1024 % stride for size in sizes):
            raise ValueError("each ring must contain at least two whole spaced nodes")
    variants = {"sharing": ["true", "false", "separate"], "window": ["nop", "gpr"], "branch": ["grouped", "shuffled"],
                "returns": ["flat", "nested"], "fma": ["addend", "multiplicand"],
                "forward": ["match8", "match4", "contained-low", "contained-high", "narrow-wide",
                            "partial8", "disjoint", "unaligned8", "split8"]}.get(args.mode, ["default"])
    if args.mode == "batch":
        cases = [{"lines": n, "variant": v} for n in args.lines for v in ("peer-write", "peer-read", "self-read", "timer")]
    elif args.mode == "returns":
        cases = [{"depth": depth, "variant": v} for depth in args.depths for v in variants]
    elif args.mode == "window":
        cases = [{"size_kib_per_stream": size, "gap": gap, "variant": v}
                 for size in sizes for gap in args.gaps for v in variants]
    elif args.mode == "cache":
        cases = [{"size_kib_per_stream": size, "variant": "default"} for size in sizes]
    else:
        cases = [{"variant": v} for v in variants]
    for case in cases:
        if "size_kib_per_stream" in case:
            nodes = case["size_kib_per_stream"] * 1024 // stride
            case.update(nodes_per_stream=nodes, measured_laps_per_stream=args.steps / nodes)
    rng = random.Random(args.seed)
    rows = []
    start = datetime.now(timezone.utc).isoformat()
    with tempfile.TemporaryDirectory(prefix="cpu-probe-") as tmp:
        exe, env, toolchain = build(args, Path(tmp))
        for repeat in range(args.trials):
            order = list(range(len(cases)))
            rng.shuffle(order)
            seed = (args.seed + repeat) & 0xffffffff
            for case_id in order:
                c = cases[case_id]
                params = [args.mode, -1 if cpu is None else cpu, -1 if peer is None else peer, args.steps,
                          seed, c.get("lines", c.get("size_kib_per_stream", 0)), stride, c.get("gap", c.get("depth", 0)), c["variant"]]
                proc = subprocess.run([str(exe), *map(str, params)], env=env, capture_output=True,
                                      text=True, errors="replace", timeout=args.timeout)
                if proc.returncode:
                    raise ValueError("native %s failed (%d): %s" % (args.mode, proc.returncode, proc.stderr.strip()))
                row = json.loads(proc.stdout)
                if cpu is not None and (row["cpu_before"] != cpu or row["cpu_after"] != cpu):
                    raise ValueError("anchor CPU differed from the requested CPU")
                row.update(case=case_id, trial=repeat + 1, seed=seed)
                rows.append(row)
    summary = []
    for index, case in enumerate(cases):
        samples = [row for row in rows if row["case"] == index]
        times = [r["elapsed_ns"] / r["units"] for r in samples]
        cycles = [r["cycles"] / r["units"] for r in samples if r["cycles"] is not None]
        summary.append(dict(case, ns_median=median(times), ns_min=min(times), ns_max=max(times),
                            cycles_median=median(cycles) if cycles else None, full_pmu_samples=len(cycles)))
    return {"mode": args.mode, "start_utc": start, "end_utc": datetime.now(timezone.utc).isoformat(),
            "inventory": facts, "build": toolchain, "cpu": cpu, "peer": peer,
            "placement": "requested and checked" if cpu is not None else "unbound",
            "steps_requested": args.steps, "unit": UNITS[args.mode], "stride_bytes": stride,
            "stride_source": stride_source, "cases": cases, "samples": rows, "summary": summary}


def main():
    args = arguments()
    facts = inventory()
    report = facts if args.mode == "inventory" else experiment(args, facts)
    data = json.dumps(report, indent=2, ensure_ascii=True, allow_nan=False)
    if args.out:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=args.out.parent,
                                         prefix=".probe-", delete=False) as f:
            temporary = Path(f.name)
        try:
            temporary.write_text(data + "\n", encoding="utf-8")
            os.replace(temporary, args.out)
        finally:
            if temporary.exists():
                temporary.unlink()
    else:
        print(data)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as err:
        sys.exit(str(err))
