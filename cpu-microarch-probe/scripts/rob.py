#!/usr/bin/env python3
"""Check whether effective lookahead changes with the order of matched fillers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from prf import collect, save
from probe import csv_numbers, positive
from rob_score import summarize


def patterns(isa, ops):
    # AArch64 shifted-register ADD genuinely writes XZR; ADD-immediate Rd=31
    # denotes SP. x86 multi-byte NOP contains an address encoding but no load.
    ops["discard"] = "add xzr, x3, x4" if isa == "aarch64" else "nopl (%rcx)"
    return {
        "nop": ("nop",), "gpr": ("gpr",), "discard": ("discard",),
        "no_write_interleaved": ("discard", "nop") * 8,
        "no_write_grouped": ("discard",) * 8 + ("nop",) * 8,
        "few_writes_interleaved": (("gpr",) + ("nop",) * 7) * 2,
        "few_writes_grouped": ("gpr",) * 2 + ("nop",) * 14,
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="new evidence directory")
    p.add_argument("--cpu", type=int)
    p.add_argument("--gaps", type=csv_numbers, default=list(range(0, 513, 16)))
    p.add_argument("--sizes-kib", type=csv_numbers, default=[8, 65536])
    p.add_argument("--steps", type=positive, default=16384)
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--seed", type=int, default=119)
    p.add_argument("--cxx", default=os.environ.get("CXX", "g++"))
    args = p.parse_args()
    if len(args.gaps) < 4 or 0 not in args.gaps or any(g % 16 for g in args.gaps):
        p.error("choose at least four gaps including 0, all multiples of 16 for matched compositions")
    args.alt_ops = False
    args.variants = None
    rows, manifest = collect(args, patterns, (Path(__file__), Path(__file__).with_name("rob_score.py")))
    result = summarize(rows, manifest)
    save(args.out / "score.json", result)
    print(json.dumps(result["pairs"], indent=2))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        sys.exit(str(err))
