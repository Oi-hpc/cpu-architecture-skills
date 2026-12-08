#!/usr/bin/env python3
"""Compare fixed gem5 and hardware predictions for code-layout changes on a new input."""
import argparse
import hashlib
import json
import os
import random
import re
import subprocess
from pathlib import Path
from statistics import median

from fe_common import write_json
from probe import positive


def file_hash(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def model_counts(folder, steps):
    events = json.loads((folder / "roi-events.json").read_text())
    if [r["cause"] for r in events[:3]] != ["switchcpu", "workbegin", "workend"] or events[-1]["code"] != 0:
        raise ValueError("gem5 did not complete warmup, ROI and checksum")
    blocks = re.findall(
        r"Begin Simulation Statistics(.*?)End Simulation Statistics", (folder / "stats.txt").read_text(), re.S
    )
    for block in blocks:
        stats = {w[0]: w[1] for l in block.splitlines() if len(w := l.split()) >= 2}
        if int(stats.get("finalTick", -1)) == events[2]["tick"]:
            log = (folder / "console.log").read_text(errors="replace")
            if not any(
                json.loads(line).get("value") == steps
                for line in log.splitlines()
                if line.startswith('{"value":')
            ):
                raise ValueError("gem5 output checksum missing")
            return {
                name: int(stats["system.detailed." + path])
                for name, path in [
                    ("cycles", "numCycles"),
                    ("instructions", "commitStats0.numUserInsts"),
                    ("branch_misses", "commit.branchMispredicts"),
                ]
            }
    raise ValueError("no statistics for the measured workend")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for opt in ("native", "out", "gem5", "config", "profile"):
        p.add_argument("--" + opt, required=True, type=Path)
    p.add_argument("--cpu", required=True, type=int)
    p.add_argument("--gap", type=int, default=32)
    p.add_argument("--steps", type=positive, default=4096)
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--seed", type=positive, default=3950)
    a = p.parse_args()
    sweep = json.loads((a.native / "plan.json").read_text())
    if (
        a.seed in range(sweep["seed"], sweep["seed"] + sweep["trials"])
        or a.seed > 2**32 - 1
        or a.steps % 2
        or a.trials < 3
        or len(sweep["offsets"]) < 2
        or a.gap not in sweep["gaps"]
        or a.cpu not in os.sched_getaffinity(0)
    ):
        p.error("use a fresh 32-bit seed, measured gap, at least two layouts and three hardware trials")
    offsets = [sweep["offsets"][0], sweep["offsets"][-1]]
    a.out.mkdir(parents=True, exist_ok=False)
    cases = []
    for k in ("nop", "jump"):
        for o in offsets:
            folder = a.native / ("%s-%d" % (k, o))
            manifest = json.loads((folder / "manifest.json").read_text())
            elf = (folder / "probe").resolve()
            if "m5ops_sha256" not in manifest or file_hash(elf) != manifest["elf_sha256"]:
                raise ValueError("build the marked ELF using history.py --m5ops")
            for m in ("correlated", "independent"):
                cases.append(
                    dict(
                        kind=k,
                        offset=o,
                        input=m,
                        elf=str(elf),
                        sha256=manifest["elf_sha256"],
                        index=sweep["symbols"].index("history_%d" % a.gap),
                        pc=manifest["addresses"]["history_%d" % a.gap],
                    )
                )
    write_json(
        a.out / "plan.json",
        dict(
            seed=a.seed,
            gap=a.gap,
            iterations=a.steps,
            trials=a.trials,
            cpu=a.cpu,
            frozen={k: file_hash(getattr(a, k)) for k in ("gem5", "config", "profile")},
            cases=cases,
        ),
    )
    predictions = []
    for i, c in enumerate(cases):
        folder = (a.out / ("sim-%d" % i)).resolve()
        folder.mkdir()
        command = [
            a.gem5.resolve(),
            "--listener-mode=off",
            "-d",
            folder,
            a.config.resolve(),
            "--profile",
            a.profile.resolve(),
            c["elf"],
            str(c["index"]),
            str(a.steps),
            str(a.seed),
            c["input"],
            "-",
            "se",
        ]
        with (folder / "console.log").open("w") as log:
            subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
        predictions.append(model_counts(folder, a.steps))
    write_json(
        a.out / "predictions.json", predictions
    )  # commit the signs before observing the new hardware labels
    rng = random.Random(a.seed)
    hw = {}
    with (a.out / "samples.jsonl").open("x", buffering=1) as raw:
        for trial in range(a.trials):
            order = list(range(len(cases)))
            rng.shuffle(order)
            for i in order:
                c = cases[i]
                row = json.loads(
                    subprocess.check_output(
                        [c["elf"], str(c["index"]), str(a.steps), str(a.seed), c["input"], "-", "native"],
                        text=True,
                        preexec_fn=lambda: os.sched_setaffinity(0, {a.cpu}),
                        timeout=60,
                    )
                )
                if (
                    row["value"] != a.steps
                    or (row["cpu_before"], row["cpu_after"]) != (a.cpu, a.cpu)
                    or row["cycles"] is None
                ):
                    raise ValueError("native holdout measurement failed integrity checks")
                if row["instructions"] is None or abs(row["instructions"] - (a.gap + 6) * a.steps) > 2048:
                    raise ValueError("retired instruction count does not match the AArch64 holdout loop")
                hw[i, trial] = row
                print(json.dumps(dict(case=i, trial=trial, **row)), file=raw)
    effects = []
    for i, left in enumerate(cases):
        if left["offset"] != offsets[0]:
            continue
        j = next(
            j
            for j, c in enumerate(cases)
            if c["offset"] == offsets[1] and c["kind"] == left["kind"] and c["input"] == left["input"]
        )
        metrics = {}
        for key in ("cycles", "branch_misses"):
            if any(hw[n, t][key] is None for n in (i, j) for t in range(a.trials)):
                metrics[key] = None
                continue
            ds = [(hw[j, t][key] - hw[i, t][key]) / a.steps for t in range(a.trials)]
            model = (predictions[j][key] - predictions[i][key]) / a.steps
            # Full repeat range excluding zero plus a minimum 2-event / ROI floor.
            resolved = min(ds) > 2 / a.steps or max(ds) < -2 / a.steps
            metrics[key] = dict(
                hardware=median(ds),
                repeat_range=[min(ds), max(ds)],
                model=model,
                direction=("same" if median(ds) * model > 0 else "missed")
                if resolved
                else "hardware_unresolved",
            )
        effects.append(
            dict(
                kind=left["kind"],
                input=left["input"],
                from_offset=offsets[0],
                to_offset=offsets[1],
                per_input=metrics,
            )
        )
    write_json(
        a.out / "score.json",
        dict(
            cases=cases,
            predictions=predictions,
            layout_effects=effects,
            unit="change per input, second layout minus first",
        ),
    )


if __name__ == "__main__":
    main()
