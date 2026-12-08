#!/usr/bin/env python3
"""Measure native direct-branch throughput and matched-span sequential fetch on Linux."""
import argparse
import hashlib
import json
import os
import platform
import random
import shutil
import subprocess
import sys
from collections import defaultdict
from pathlib import Path
from statistics import median

from platform_info import inventory
from probe import csv_numbers, positive


def assembly(cases, isa):
    arm = isa == "aarch64"
    text = [".text"]
    for idx, c in enumerate(cases):
        name = "btb_%d" % idx
        stride = c["stride"]
        body, end = name + "_body", name + "_end"
        text.append(".balign 4096")
        if c["offset"]:
            text.append(".space %d" % c["offset"])
        text += [".globl " + body, body + ":", ".rept %d" % c["sites"]]
        if c["mode"] == "direct":
            text += (["b 1f", ".space %d" % (stride - 4), "1:"] if arm else
                     [".byte 0xe9", ".long %d" % (stride - 5), ".space %d" % (stride - 5)])
        elif arm:
            text += [".rept %d" % (stride // 4), "nop", ".endr"]
        else:
            text += [".rept %d" % (stride // 8), ".byte 0x0f,0x1f,0x84,0,0,0,0,0", ".endr"]
        text += [".endr", ".globl " + end, end + ":"]
        text += (["add x0,x0,#1", "subs x1,x1,#1", "b.eq 2f", "b " + body, "2: ret"] if arm else
                 ["inc %rax", "sub $1,%rdi", "jz 2f", "jmp " + body, "2: ret"])
        text += [".globl " + name, name + ":"]
        text += (["mov x1,x0", "mov x0,#0", "b " + body] if arm else ["xor %eax,%eax", "jmp " + body])
    text.append('.section .note.GNU-stack,"",%progbits')
    return "\n".join(text) + "\n"


def table(cases):
    declarations, entries = [], []
    for idx, c in enumerate(cases):
        name = "btb_%d" % idx
        declarations += ["extern uint64_t %s(uint64_t);" % name,
                         "extern const unsigned char %s_body[], %s_end[];" % (name, name)]
        entries.append("{%s,%s_body,%s_end,%d,%d,%d}," %
                       (name, name, name, c["sites"], c["stride"], int(c["mode"] == "direct")))
    return "\n".join(declarations + ["static const struct layout layouts[] = {"] + entries + ["};", ""])


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def analyze(samples, cases):
    metric = "cycles" if all(r["cycles"] is not None for r in samples) else "elapsed_ns"
    curves = defaultdict(dict)
    summary = []
    by_case = defaultdict(list)
    for row in samples:
        by_case[row["case"]].append(row)
    for i, c in enumerate(cases):
        rows = sorted(by_case[i], key=lambda r: r["trial"])
        vals = [r[metric] / r["units"] for r in rows]
        point = dict(c, median_per_site=median(vals), min_per_site=min(vals), max_per_site=max(vals))
        for event in ("instructions", "l1i_misses", "itlb_misses", "branch_misses"):
            available = [r[event] / r["units"] for r in rows if r[event] is not None]
            point[event + "_per_site"] = median(available) if len(available) == len(rows) else None
        point["first_pc"] = rows[0]["first_pc"]
        point["end_pc"] = rows[0]["end_pc"]
        summary.append(point)
        curves[c["stride"], c["offset"], c["mode"]][c["sites"]] = (vals, point)

    edges = []
    for (stride, offset, mode), direct in curves.items():
        if mode != "direct":
            continue
        control = curves[stride, offset, "sequential"]
        sizes = sorted(direct)
        for lo, hi, hold in zip(sizes, sizes[1:], sizes[2:]):
            # Consecutive relative changes within each instruction mix control
            # for its own baseline. Compare paired trials, not raw NOP/branch CPI.
            n = len(direct[lo][0])
            def change(end, trial):
                dj = direct[end][0][trial] / direct[lo][0][trial] - 1
                sj = control[end][0][trial] / control[lo][0][trial] - 1
                return dj, dj - max(0, sj)
            changes = [change(hi, t) for t in range(n)]
            holds = [change(hold, t) for t in range(n)]
            matched = sum(d >= 0.15 and delta >= 0.10 and h >= 0.15 and dh >= 0.10
                          for (d, delta), (h, dh) in zip(changes, holds))
            if n < 3 or matched * 5 < n * 4:
                continue
            rise, missing = [], []
            for ev, floor in (("l1i_misses_per_site", 0.01), ("itlb_misses_per_site", 0.001)):
                low, high = direct[lo][1][ev], direct[hi][1][ev]
                if low is None or high is None:
                    missing.append(ev)
                elif high > low + floor and high > low * 1.5:
                    rise.append(ev)
            edges.append(dict(stride=stride, offset=offset, sites_open_closed=[lo, hi],
                              paired_trials=matched, trials=n, refill_counters_rising=rise,
                              unavailable_counters=missing))

    stable = []
    intervals = sorted({tuple(e["sites_open_closed"]) for e in edges})
    offsets = {c["offset"] for c in cases}
    for lo, hi in intervals:
        layouts = defaultdict(set)
        for e in edges:
            if e["sites_open_closed"] == [lo, hi] and not (e["refill_counters_rising"] or e["unavailable_counters"]):
                layouts[e["stride"]].add(e["offset"])
        strides = sorted(k for k, v in layouts.items() if v == offsets)
        if len(strides) >= 2 and len(offsets) >= 2:
            stable.append(dict(sites_open_closed=[lo, hi], strides=strides, offsets=sorted(offsets)))

    spans = defaultdict(list)
    for p in summary:
        if p["mode"] == "direct":
            spans[p["span_bytes"], p["offset"]].append(
                dict(sites=p["sites"], stride=p["stride"], cost=p["median_per_site"]))
    return dict(unit=metric + "/static site visited", curves=summary, layout_edges=edges,
                same_span=[dict(span_bytes=b, offset=o, points=v) for (b, o), v in spans.items() if len(v) > 1],
                effective_capacity_candidates=stable, physical_ways=None,
                ways_reason="These aggregate regular layouts do not uniquely identify set count, indexing and ways.")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cpu", type=int)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--sites", type=csv_numbers, default=[32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384])
    p.add_argument("--strides", type=csv_numbers, default=[8, 16, 32, 64])
    p.add_argument("--offsets", type=csv_numbers, default=[0, 64], help="ordinary page-relative body origins in bytes")
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--target-sites", type=positive, default=262144, help="minimum timed site visits per sample")
    p.add_argument("--warm-laps", type=positive, default=16)
    p.add_argument("--seed", type=int, default=950)
    p.add_argument("--cc", default=os.environ.get("CC", "cc"))
    p.add_argument("--m5ops", type=Path, help="link a static dual-mode ELF with the AArch64 gem5 ROI marker object")
    p.add_argument("--l1i-event", type=lambda s: int(s, 0), help="optional documented Linux raw event selector")
    p.add_argument("--itlb-event", type=lambda s: int(s, 0), help="optional documented Linux raw event selector")
    a = p.parse_args()
    isa = platform.machine().lower()
    if sys.platform != "linux" or isa not in ("x86_64", "aarch64") or sys.byteorder != "little":
        p.error("native little-endian x86-64 or AArch64 Linux is required")
    if min(a.sites) < 2 or any(s < 8 or s % 8 for s in a.strides):
        p.error("use at least two sites and strides >= 8 divisible by 8")
    if any(o >= 4096 or o % 8 for o in a.offsets):
        p.error("use page-relative offsets < 4096 divisible by 8")
    if max(a.sites)*max(a.strides) > 16*1024**2 or 2*len(a.offsets)*sum(a.sites)*sum(a.strides) > 128*1024**2:
        p.error("reduce the size of the generated code matrix")
    if any(e is not None and not 0 <= e <= 0xffffffffffffffff for e in (a.l1i_event, a.itlb_event)):
        p.error("raw event selectors must be unsigned 64-bit values")
    allowed = os.sched_getaffinity(0)
    cpu = min(allowed) if a.cpu is None else a.cpu
    if cpu not in allowed:
        p.error("requested CPU outside affinity mask")
    compiler = shutil.which(a.cc)
    if not compiler:
        p.error("GNU-compatible Linux C compiler required")
    facts = inventory()
    os.sched_setaffinity(0, {cpu})
    cases = [dict(sites=n, stride=s, offset=o, mode=m, span_bytes=n*s)
             for n in sorted(a.sites) for s in a.strides for o in a.offsets for m in ("direct", "sequential")]
    out = a.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    asm, header, exe, driver = (out / n for n in ("layouts.S", "btb_table.h", "native", "btb_driver.c"))
    asm.write_text(assembly(cases, isa), encoding="ascii")
    header.write_text(table(cases), encoding="ascii")
    shutil.copyfile(Path(__file__).with_name("btb_driver.c"), driver)
    cmd = [compiler, "-O2", "-std=c11", "-fno-pie", "-no-pie", str(driver), str(asm), "-o", str(exe)]
    if a.m5ops:
        if isa != "aarch64":
            p.error("the supported Kunpeng gem5 configuration needs an AArch64 ELF")
        marker = a.m5ops.resolve(strict=True)
        cmd[1:1] = ["-DBTB_M5", "-static"]
        cmd += [str(marker)]
    subprocess.run(cmd, check=True)
    raw_events = ["generic" if e is None else hex(e) for e in (a.l1i_event, a.itlb_event)]
    files = [Path(__file__), driver, asm, header, exe]
    meta = dict(host=platform.node(), isa=isa, cpu=cpu, inventory=facts, cases=cases, trials=a.trials, seed=a.seed,
                warm_laps=a.warm_laps, target_sites=a.target_sites, event_selectors=raw_events,
                build_command=cmd, sha256={f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files},
                compiler=subprocess.check_output([compiler, "--version"], text=True).splitlines()[0])
    if a.m5ops:
        meta["m5ops_sha256"] = hashlib.sha256(marker.read_bytes()).hexdigest()
    write_json(out / "manifest.json", meta)
    order = list(range(len(cases)))
    rng = random.Random(a.seed)
    samples = []
    with (out / "samples.jsonl").open("x", encoding="utf-8") as raw:
        for trial in range(a.trials):
            rng.shuffle(order)
            for case_id in order:
                c = cases[case_id]
                n = c["sites"]
                laps = max(8, (a.target_sites + n - 1) // n)
                params = [str(case_id), str(cpu), str(laps), str(a.warm_laps), *raw_events]
                row = json.loads(subprocess.check_output([str(exe), *params], text=True, timeout=90))
                if row["cpu_after"] != cpu or row["first_pc"] % 4096 != c["offset"]:
                    raise ValueError("CPU or linked body placement changed")
                per_site = 1 if c["mode"] == "direct" else c["stride"] // (4 if isa == "aarch64" else 8)
                expected = (per_site * n + 4) * laps
                if row["instructions"] is not None and abs(row["instructions"] - expected) > 2048 + 0.005 * expected:
                    raise ValueError("retired work disagrees with linked kernel")
                row.update(case=case_id, trial=trial, laps=laps, units=n*laps, expected_instructions=expected)
                samples.append(row)
                print(json.dumps(row), file=raw, flush=True)
    result = analyze(samples, cases)
    write_json(out / "score.json", result)
    print(json.dumps({k: result[k] for k in ("unit", "effective_capacity_candidates", "physical_ways")}))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
