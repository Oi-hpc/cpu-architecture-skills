"""Effective overlap brackets for matched ROB filler pairs."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
from statistics import median

PAIRS = (("no_write_interleaved", "no_write_grouped"),
         ("few_writes_interleaved", "few_writes_grouped"))


def summarize(rows, manifest):
    sizes = manifest["sizes_kib"]
    hot, slow = sizes
    n = manifest["trials"]
    patterns = manifest["patterns"]
    cases = manifest["cases"]
    expected = {(c["variant"], c["gap"], k, t) for c in cases for k in sizes for t in range(n)}
    keys = [(r["variant"], r["gap"], r["kib"], r["trial"]) for r in rows]
    if set(keys) != expected or len(keys) != len(expected):
        raise ValueError("incomplete or duplicated ROB samples")
    if any(r["cpu_before"] != manifest["cpu"] or r["cpu_after"] != manifest["cpu"] or
           r["units"] != 2 * manifest["steps"] for r in rows):
        raise ValueError("CPU or load count differs from requested ROI")
    pmu = all(r["cycles"] is not None for r in rows)
    ins_known = all(r["instructions"] is not None for r in rows)
    mismatch = any(r["instructions"] is not None and abs(r["instructions"] -
                   r["units"] * (r["gap"] + 2)) >= 1500 + 0.002 * r["units"] for r in rows)
    metric = "cycles" if pmu else "elapsed_ns"
    times = {k: r[metric] / r["units"] for k, r in zip(keys, rows)}
    gaps = sorted({c["gap"] for c in cases})
    required = max(3, math.ceil(0.8 * n))
    enough = not mismatch and n >= required

    def baseline(v, t):
        return times[v, 0, slow, t]

    def extra(v, gap, t):
        return ((times[v, gap, slow, t] - baseline(v, t)) -
                (times[v, gap, hot, t] - times[v, 0, hot, t]))

    brackets, curves = {}, {}
    for v in patterns:
        bounds = []
        curves[v] = [dict(gap=g, hot=median(times[v, g, hot, t] for t in range(n)),
                          slow=median(times[v, g, slow, t] for t in range(n))) for g in gaps]
        for t in range(n):
            base = baseline(v, t)
            if base <= 2 * times[v, 0, hot, t]:
                continue
            crossed = [(times[v, g, slow, t] >= 1.5 * base and extra(v, g, t) >= 0.25 * base)
                       for g in gaps]
            for i in range(1, len(gaps) - 1):
                if crossed[i] and crossed[i + 1]:
                    bounds.append((gaps[i - 1], gaps[i]))
                    break
        qualified = enough and len(bounds) >= required
        brackets[v] = dict(median_gap=[median(x) for x in zip(*bounds)] if qualified else None,
                           observed_span=[min(b[0] for b in bounds), max(b[1] for b in bounds)] if bounds else None,
                           crossings=len(bounds), trials=n)

    comparisons = []
    for a, b in PAIRS:
        if sorted(patterns[a]) != sorted(patterns[b]):
            raise ValueError("paired fillers differ in composition")
        ea, eb = brackets[a]["median_gap"], brackets[b]["median_gap"]
        # Require independent trial support at adjacent gaps between the two
        # brackets. A single noisy sample or a hot-path throughput change is
        # insufficient evidence of order-sensitive overlap.
        direction = 0
        if ea and eb and ea[1] < eb[0]:
            direction = 1
        if ea and eb and eb[1] < ea[0]:
            direction = -1
        support, consecutive = [], False
        if direction:
            first, last = (ea[1], eb[0]) if direction == 1 else (eb[1], ea[0])
            prev = False
            for g in gaps:
                if first <= g <= last:
                    hits = sum(direction * (extra(a, g, t) - extra(b, g, t)) >
                               0.05 * median((baseline(a, t), baseline(b, t))) for t in range(n))
                    strong = hits >= required
                    if strong:
                        support.append(g)
                    consecutive |= prev and strong
                    prev = strong
        status = "unresolved"
        if consecutive and enough:
            status = "order_sensitive" if pmu and ins_known else "timing_only_order_sensitive"
        elif ea and eb:
            status = "no_separated_transition_observed"
        comparisons.append(dict(first=a, second=b, status=status, supported_gaps=support,
                                instructions_per_block=dict(Counter(patterns[a])),
                                earlier=a if consecutive and direction == 1 else b if consecutive else None))
    return dict(unit=("core cycles" if pmu else "ns") + "/load", gaps_in="filler instructions per adjacent load interval",
                pmu_complete=pmu, instructions_consistent=False if mismatch else True if ins_known else None,
                curves=curves, effective_transitions=brackets, pairs=comparisons, physical_rob_entries=None)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    d = p.parse_args().directory
    manifest = json.loads((d / "manifest.json").read_text())
    rows = [json.loads(s) for s in (d / "samples.jsonl").read_text().splitlines()]
    print(json.dumps(summarize(rows, manifest), indent=2, allow_nan=False))
