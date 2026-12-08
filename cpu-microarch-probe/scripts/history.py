#!/usr/bin/env python3
"""Measure performance of same-process branches with correlated outcomes and varied code layout."""
import argparse
import json
import os
import platform
import random
import subprocess
from pathlib import Path
from statistics import median

from fe_common import NativeSweep, write_json
from probe import csv_numbers, positive


def program(isa, kind, gaps, offset):
    arm = isa == "aarch64"
    if not arm and isa != "x86_64":
        raise ValueError("requires native AArch64 or x86-64")
    pad = "nop" if arm else ".byte 0x90"
    gap_op = (
        {"nop": "nop", "jump": "b .+4", "taken": "cbz wzr, .+4", "fall": "cbnz wzr, .+4"}
        if arm
        else {
            "nop": ".byte 0x66,0x90",
            "jump": ".byte 0xeb,0",
            "taken": ".byte 0x74,0",
            "fall": ".byte 0x75,0",
        }
    )[kind]
    out = [".text"]
    for g in gaps:
        sym = "history_%d" % g
        out += [
            ".balign 64",
            ".rept %d" % (offset // (4 if arm else 1)),
            pad,
            ".endr",
            ".global " + sym,
            ".type " + sym + ",%function",
            sym + ":",
        ]
        if arm:
            out += ["mov x2,#0", "1: ldrb w3,[x1],#1", "tbz w3,#0,2f", "add x2,x2,#1", "2:"]
        else:
            out += [
                "xor %eax,%eax",
                "1: movzbl (%rsi),%ecx",
                "inc %rsi",
                "test $1,%cl",
                "jz 2f",
                "inc %rax",
                "2: cmp %edi,%edi",
            ]
        out += ["fill_%d:" % g, ".rept %d" % g, gap_op, ".endr"]
        out += (
            ["tbz w3,#1,3f", "add x2,x2,#1", "3: subs x0,x0,#1", "b.ne 1b", "mov x0,x2", "ret"]
            if arm
            else ["test $2,%cl", "jz 3f", "inc %rax", "3: dec %rdi", "jnz 1b", "ret"]
        )
        out += [".size %s,.-%s" % (sym, sym), ".rept %d" % ((48 - offset) // (4 if arm else 1)), pad, ".endr"]
    return "\n".join(out + ['.section .note.GNU-stack,"",%progbits', ""])


def verify_text(base, other, gaps):
    """The linked .text must differ only in the declared fixed-width filler words."""
    if base.addresses != other.addresses:
        raise ValueError("linked kernel locations changed")
    a, b = [(obj.out / "text.bin").read_bytes() for obj in (base, other)]
    if len(a) != len(b):
        raise ValueError("linked text size changed")
    header = subprocess.check_output(["objdump", "-h", str(base.elf)], text=True)
    vma = int(next(line.split()[3] for line in header.splitlines() if line.split()[1:2] == [".text"]), 16)
    nm = subprocess.check_output(["nm", "-n", str(base.elf)], text=True)
    starts = {w[2]: int(w[0], 16) - vma for line in nm.splitlines() if len(w := line.split()) == 3}
    expected = bytearray(a)
    arm = base.manifest["isa"] == "aarch64"
    name = other.out.name.split("-")[0]
    words = (
        {"nop": "1f2003d5", "jump": "01000014", "taken": "3f000034", "fall": "3f000035"}
        if arm
        else {"nop": "6690", "jump": "eb00", "taken": "7400", "fall": "7500"}
    )
    nop, op = bytes.fromhex(words["nop"]), bytes.fromhex(words[name])
    for gap in gaps:
        pos = starts["fill_%d" % gap]
        if expected[pos : pos + len(op) * gap] != nop * gap:
            raise ValueError("unexpected control instructions")
        expected[pos : pos + len(op) * gap] = op * gap
    if expected != b:
        raise ValueError("ELF differs outside the declared filler or instruction encoding is wrong")


def summarize(rows, gaps, kinds, offsets, trials, steps, isa):
    by = {(r["kind"], r["offset"], r["gap"], r["seed"], r["input"]): r for r in rows}
    seeds = sorted({r["seed"] for r in rows})
    if (
        len(seeds) != trials
        or len(by) != len(rows)
        or len(rows) != len(gaps) * len(kinds) * len(offsets) * trials * 2
    ):
        raise ValueError("incomplete paired history sweep")
    base_insts = 6 if isa == "aarch64" else 10
    checked = [r for r in rows if r["instructions"] is not None]
    for r in checked:
        if abs(r["instructions"] - (r["gap"] + base_insts) * steps) > 2048:
            raise ValueError("retired work does not match the linked loop")
    layouts = []
    instructions = []

    def paired_effect(left, right):
        metrics = {}
        for key in ("cycles", "branch_misses", "instructions", "branches"):
            if any(a[key] is None or b[key] is None for a, b in zip(left, right)):
                metrics[key] = None
                continue
            ds = [(b[key] - a[key]) / steps for a, b in zip(left, right)]
            metrics[key] = dict(
                median=median(ds),
                min=min(ds),
                max=max(ds),
                positive=sum(d > 0 for d in ds),
                negative=sum(d < 0 for d in ds),
                pairs=len(ds),
            )
        return metrics

    curves = []
    findings = []
    for offset in offsets:
        for kind in kinds:
            status = []
            for gap in gaps:
                paired = [
                    (by[kind, offset, gap, s, "independent"], by[kind, offset, gap, s, "correlated"])
                    for s in seeds
                ]
                if any(
                    a["branches"] is not None
                    and b["branches"] is not None
                    and abs(a["branches"] - b["branches"]) > 2048
                    for a, b in paired
                ):
                    raise ValueError("matched input streams differ in retired branch work")
                for mode in ("independent", "correlated"):
                    right = [by[kind, offset, gap, s, mode] for s in seeds]
                    tag = dict(kind=kind, offset=offset, gap=gap, input=mode)
                    if offset != offsets[0]:
                        left = [by[kind, offsets[0], gap, s, mode] for s in seeds]
                        layouts.append(
                            dict(
                                **tag, reference_offset=offsets[0], delta_per_input=paired_effect(left, right)
                            )
                        )
                    if kind != "nop":
                        left = [by["nop", offset, gap, s, mode] for s in seeds]
                        instructions.append(
                            dict(**tag, reference_kind="nop", delta_per_input=paired_effect(left, right))
                        )
                complete = all(
                    a["branch_misses"] is not None and b["branch_misses"] is not None for a, b in paired
                )
                gains = (
                    [(a["branch_misses"] - b["branch_misses"]) / steps for a, b in paired] if complete else []
                )
                # A 5% change per input and same direction in 80% of trials is an operational detection limit.
                detected = bool(
                    len(gains) >= 3
                    and median(gains) > 0.05
                    and sum(v > 0.025 for v in gains) * 5 >= 4 * trials
                )
                status.append(detected if complete and trials >= 3 else None)
                curves.append(
                    dict(
                        kind=kind,
                        offset=offset,
                        gap=gap,
                        benefit_misses_per_input=median(gains) if gains else None,
                        trial_range=[min(gains), max(gains)] if gains else None,
                        detected=status[-1],
                    )
                )
            bound = None
            if all(v is not None for v in status) and status[0]:
                if all(status):
                    bound = {"through_gap": gaps[-1]}
                else:
                    first = status.index(False)
                    if len(status) - first >= 2 and not any(status[first:]):
                        bound = {"loss_bracket": [gaps[first - 1], gaps[first]]}
            findings.append(dict(kind=kind, offset=offset, behavior=bound))
    return {
        "unit": "retired branch misses per input (whole hot loop)",
        "curves": curves,
        "ranges": findings,
        "retired_work_checked": len(checked),
        "windows": len(rows),
        "layout_effects": layouts,
        "filler_effects": instructions,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--cpu", type=int, required=True)
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--steps", type=positive, default=32768)
    p.add_argument("--seed", type=int, default=950)
    p.add_argument("--gaps", type=csv_numbers, default=[0, 4, 16, 32, 64, 128, 192, 256])
    p.add_argument("--offsets", type=csv_numbers, default=[0, 16, 48])
    p.add_argument("--m5ops", type=Path, help="link static ELF with AArch64 gem5 ROI marker object")
    a = p.parse_args()
    if (
        a.steps % 2
        or a.steps > 2**27
        or a.seed < 1
        or a.seed + a.trials > 2**32
        or min(a.gaps) != 0
        or max(a.gaps) > 2048
        or any(v % 4 or v > 48 for v in a.offsets)
    ):
        p.error(
            "choose even steps, positive 32-bit seeds, gaps including zero up to 2048, aligned offsets 0..48"
        )
    a.out.mkdir(parents=True, exist_ok=False)
    gaps = sorted(a.gaps)
    symbols = ["history_%d" % g for g in gaps]
    kinds = ["nop", "jump", "taken", "fall"]
    builds = {}
    for offset in a.offsets:
        for kind in kinds:
            dest = a.out / ("%s-%d" % (kind, offset))
            job = NativeSweep(
                dest, program(platform.machine(), kind, gaps, offset), symbols, a.cpu, m5ops=a.m5ops
            )
            builds[kind, offset] = job
            verify_text(builds["nop", offset], job, gaps)
            ref = builds[kind, a.offsets[0]].addresses
            if any(job.addresses[s] - ref[s] != offset - a.offsets[0] for s in symbols):
                raise ValueError("actual code movement differs from requested offset")
    write_json(
        a.out / "plan.json",
        dict(
            steps=a.steps,
            trials=a.trials,
            seed=a.seed,
            offsets=a.offsets,
            gaps=gaps,
            kinds=kinds,
            isa=platform.machine(),
            symbols=symbols,
            cpu=a.cpu,
        ),
    )
    rng = random.Random(a.seed)
    rows = []
    with (a.out / "samples.jsonl").open("x", buffering=1) as raw:
        for t in range(a.trials):
            cases = [(k, o, g, m) for k, o in builds for g in gaps for m in ("independent", "correlated")]
            rng.shuffle(cases)
            for k, o, g, m in cases:
                seed = a.seed + t
                row = builds[k, o].run("history_%d" % g, a.steps, seed, m)
                if row["value"] != a.steps:
                    raise ValueError("branch output checksum differs")
                row.update(kind=k, offset=o, gap=g, input=m, seed=seed)
                rows.append(row)
                print(json.dumps(row), file=raw)
    write_json(
        a.out / "score.json", summarize(rows, gaps, kinds, a.offsets, a.trials, a.steps, platform.machine())
    )


if __name__ == "__main__":
    main()
