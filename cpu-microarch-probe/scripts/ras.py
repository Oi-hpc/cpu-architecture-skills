#!/usr/bin/env python3
"""Matched shallow/nested return-depth sweeps for native Linux."""
import argparse
import json
import math
import platform
import random
import re
import statistics
import sys
from pathlib import Path


def positive(s):
    n = int(s)
    if n <= 0:
        raise argparse.ArgumentTypeError("expected a positive number")
    return n


def parse_depths(s):
    depths = sorted({positive(n) for n in s.split(",")})
    if not depths or depths[0] != 1 or depths[-1] > 256:
        raise argparse.ArgumentTypeError("include depth 1 and choose depths <= 256")
    return depths


def discover_return_event(cpu, root=Path("/sys/bus/event_source/devices")):
    # Only accept aliases with a documented retired mispredicted-return meaning.
    # Linux PMU sysfs aliases are not present on every CPU or kernel.
    aliases = ("br_misp_retired.near_return", "branch_ret_indir_mispred_nonspec")
    for pmu in sorted(root.glob("*")):
        try:
            if (pmu / "type").read_text().strip() != "4":
                continue
            includes = pmu / "cpus"
            if includes.is_file():
                spans = [list(map(int, x.split("-"))) for x in includes.read_text().strip().split(",")]
                if not any(span[0] <= cpu <= span[-1] for span in spans):
                    continue
            for alias in aliases:
                file = pmu / "events" / alias
                if not file.is_file():
                    continue
                config = 0
                for term in file.read_text().strip().split(","):
                    key, value = term.split("=")
                    # Generic PERF_TYPE_RAW supports only the config word in this runner.
                    fmt = (pmu / "format" / key).read_text().strip()
                    m = re.fullmatch(r"config:(\d+)(?:-(\d+))?", fmt)
                    if not m:
                        break
                    lo, hi = int(m[1]), int(m[2] or m[1])
                    bits = int(value, 0)
                    if hi < lo or bits < 0 or bits.bit_length() > hi - lo + 1:
                        break
                    config |= bits << lo
                else:
                    return config, str(file)
        except (OSError, ValueError):
            continue
    return None, None


def sym(depth, nested):
    return "ras_%s_%d" % ("nested" if nested else "flat", depth)


def kernel(isa, depth, nested):
    name = sym(depth, nested)
    loc = ".L" + name + "_"
    finish, loop_end, leaf = loc + "finish", loc + "next", loc + "ret"
    first = loc + "1"
    lines = [".p2align 6", ".globl " + name, ".type " + name + ",%function", name + ":"]
    if isa == "aarch64":
        lines += ["hint #34", "mov x2, x0", "mov x0, #0", "cbz x2, " + finish]
    else:
        lines += ["endbr64", "mov %rdi,%rcx", "xor %eax,%eax", "test %rcx,%rcx", "jz " + finish]
    for n in range(1, depth + 1):
        lines.append(loc + str(n) + ":")
        following = loc + str(n + 1)
        callee = following if nested and n < depth else leaf
        if nested:
            post = loop_end if n == 1 else leaf
        else:
            post = loop_end if n == depth else following
        if isa == "aarch64":
            lines += ["str x30,[sp,#-16]!", "bl " + callee, "ldr x30,[sp],#16", "b " + post]
        else:
            # Fixed rel32 instructions preserve all relative PCs as depth/order changes.
            lines += ["call " + callee, ".byte 0xe9", ".long " + post + "-.-4"]
    lines.append(leaf + ":")
    if isa == "aarch64":
        lines += ["add x0,x0,#1", "ret", loop_end + ":", "subs x2,x2,#1", "b.ne " + first]
    else:
        lines += ["inc %rax", "ret", loop_end + ":", "dec %rcx", "jne " + first]
    lines += [finish + ":", "ret", ".size " + name + ",.-" + name]
    return "\n".join(lines)


def program(isa, depths):
    if isa not in ("aarch64", "x86_64"):
        raise ValueError("supported targets are native AArch64 and x86-64 Linux")
    names = [sym(d, n) for d in depths for n in (False, True)]
    asm = [".text"] + [kernel(isa, d, n) for d in depths for n in (False, True)]
    asm.append('.section .note.GNU-stack,"",%progbits')
    return "\n".join(asm) + "\n", names


def sample_depths(sweep, args, depths, stage, raw, all_rows):
    tasks = [(rep, d) for rep in range(args.trials) for d in depths]
    rng = random.Random(args.seed + stage)
    rng.shuffle(tasks)
    for rep, depth in tasks:
        # Bound loop-control overhead at high depths and amortize the PMU reads.
        loops = max(256, (args.calls + depth - 1) // depth)
        order = [False, True]
        rng.shuffle(order)
        for nested in order:
            row = dict(sweep.run(sym(depth, nested), loops, args.seed + rep))
            if row["value"] != depth * loops:
                raise ValueError("call checksum failed at depth %d" % depth)
            row.update(depth=depth, nested=nested, trial=rep, stage=stage, iterations=loops)
            all_rows.append(row)
            raw.write(json.dumps(row, allow_nan=False) + "\n")
        raw.flush()


def med(vals):
    return statistics.median(vals) if vals else None


def paired_values(rows, isa):
    pairs = {}
    for row in rows:
        pairs.setdefault((row["depth"], row["trial"]), {})[row["nested"]] = row
    result = {}
    for (depth, _), pair in pairs.items():
        flat, deep = pair[False], pair[True]
        loops = flat["iterations"]
        count = loops * depth
        work = loops * (depth * (6 if isa == "aarch64" else 4) + 2)
        inst = [r["instructions"] for r in (flat, deep)]
        # Includes the fixed cost of entering/leaving the measurement in C.
        ok = None if None in inst else all(abs(x - work) <= 4096 + work * 0.002 for x in inst)
        if ok is True:
            ok = abs(inst[1] - inst[0]) <= 512 + work * 0.001
        bucket = result.setdefault(depth, {"work": [], "flat": [], "nested": [],
                                          "cycles_per_call": [], "ns_per_call": [],
                                          "branch_misses_per_chain": [], "return_misses_per_chain": []})
        bucket["work"].append(ok)
        for key, out, divisor in (("cycles", "cycles_per_call", count),
                                  ("elapsed_ns", "ns_per_call", count),
                                  ("branch_misses", "branch_misses_per_chain", loops),
                                  ("return_misses", "return_misses_per_chain", loops)):
            if all(r.get(key) is not None for r in (flat, deep)):
                bucket[out].append((deep[key] - flat[key]) / divisor)
                if key == "cycles":
                    bucket["flat"].append(flat[key] / count)
                    bucket["nested"].append(deep[key] / count)
    return result


def transition(buckets, metric, minimum):
    baseline = buckets[1][metric]
    if len(baseline) < 3:
        return None
    center = med(baseline)
    # Calibrate the background difference on depth 1, where both graphs coincide.
    noise = 4 * med([abs(n - center) for n in baseline])
    bound = center + max(noise, minimum)
    depths = sorted(buckets)
    outcomes = []
    for d in depths:
        samples, work = buckets[d][metric], buckets[d]["work"]
        if False in work or len(samples) < 3 or len(samples) != len(work):
            outcomes.append(None)
        else:
            outcomes.append(sum(n > bound for n in samples) >= math.ceil(.8 * len(samples)))
    for idx in range(1, len(depths) - 1):
        if outcomes[idx] and outcomes[idx + 1] and outcomes[idx-1] is False:
            return {"additional_depth_open_closed": [depths[idx - 1], depths[idx]],
                    "paired_delta_threshold": bound}
    return None


def score(rows, isa, raw_event):
    buckets = paired_values(rows, isa)
    # All thresholds are per stated unit. Aggregate misses can include calls,
    # jumps and the loop, and timing can include stack and fetch effects.
    tests = {"return_misses_per_chain": .5, "branch_misses_per_chain": .5,
             "cycles_per_call": 1.0, "ns_per_call": .5}
    candidates = {k: transition(buckets, k, v) for k, v in tests.items()}
    summary = []
    for d, b in sorted(buckets.items()):
        work = b["work"]
        check = (False if False in work else True if all(x is True for x in work) else None)
        summary.append({"additional_depth": d, "instruction_check": check, "pairs": len(work),
                        "flat_cycles_per_call": med(b["flat"]), "nested_cycles_per_call": med(b["nested"]),
                        "paired_median": {k: med(b[k]) for k in tests},
                        "paired_ranges": {k: [min(b[k]), max(b[k])] if b[k] else None for k in tests}})
    supported = (candidates["return_misses_per_chain"] if raw_event is not None and
                 all(row["instruction_check"] is True for row in summary) else None)
    return {"status": "return_event_transition" if supported else "unresolved",
            "effective_return_transition": supported, "observable_transitions": candidates, "depths": summary}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cpu", required=True, type=int)
    p.add_argument("--out", required=True, type=Path, help="new directory")
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--depths", type=parse_depths, default=parse_depths("1,4,8,12,16,24,32,40,48,64,96"))
    p.add_argument("--calls", type=positive, default=262144, help="target inner calls per measurement")
    p.add_argument("--seed", type=int, default=950)
    p.add_argument("--return-event", type=lambda s: int(s, 0),
                   help="target-verified PERF_TYPE_RAW config for retired mispredicted returns")
    p.add_argument("--event-source", help="model/event definition used to verify --return-event")
    a = p.parse_args()
    if a.return_event is not None and (not a.event_source or a.return_event < 0):
        p.error("give the target PMU event definition under --event-source with a nonnegative raw config")
    if a.trials < 3:
        p.error("use at least three paired trials")
    if sys.platform != "linux":
        p.error("this native probe requires Linux")
    if a.return_event is None:
        a.return_event, a.event_source = discover_return_event(a.cpu)
    from fe_common import NativeSweep
    isa = platform.machine().lower()
    # Build one binary to avoid changing any code addresses during refinement.
    all_depths = list(range(1, max(a.depths) + 1))
    asm, symbols = program(isa, all_depths)
    a.out.mkdir(parents=True, exist_ok=False)
    sweep = NativeSweep(a.out, asm, symbols, a.cpu, return_event=a.return_event)
    rows = []
    fine = set()
    with (a.out / "samples.jsonl").open("x") as raw:
        sample_depths(sweep, a, a.depths, 0, raw, rows)
        coarse = score(rows, isa, a.return_event)
        for t in coarse["observable_transitions"].values():
            if t:
                lo, hi = t["additional_depth_open_closed"]
                stride = max(1, math.ceil((hi - lo) / 12))
                fine.update(range(lo+1, hi, stride))
        fine.difference_update(a.depths)
        sample_depths(sweep, a, sorted(fine), 1, raw, rows)
    result = score(rows, isa, a.return_event)
    result.update(cpu=a.cpu, isa=isa, trials=a.trials, seed=a.seed, calls_requested=a.calls,
                  return_event=a.return_event, event_source=a.event_source,
                  coarse_depths=a.depths, refinement_depths=sorted(fine),
                  coarse_transitions=coarse["observable_transitions"])
    (a.out / "score.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(result["status"], a.out / "score.json")


if __name__ == "__main__":
    main()
