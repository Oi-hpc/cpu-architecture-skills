"""Find reproducible transitions. Counts are destination writes per load interval."""
from statistics import median


def crossing(table, name, gaps, trials, hot, slow):
    """Earliest twice-sustained 1.5x slow baseline, with hot and NOP controls."""
    bounds = []
    for t in trials:
        start = table[name, 0, slow, t]
        def passes(g):
            slow_delta = table[name, g, slow, t] - start
            extra = slow_delta - (table[name, g, hot, t] - table[name, 0, hot, t])
            if name != "nop":
                extra -= (table["nop", g, slow, t] - table["nop", 0, slow, t]) - (
                    table["nop", g, hot, t] - table["nop", 0, hot, t])
            return slow_delta >= start / 2 and extra >= start / 4
        for i in range(1, len(gaps) - 1):
            if passes(gaps[i]) and passes(gaps[i+1]):
                bounds.append((gaps[i-1], gaps[i]))
                break
    if len(bounds) < max(3, (4 * len(trials) + 4) // 5):
        return None
    return dict(median_bracket=[median(x) for x in zip(*bounds)],
                observed_span=[min(x[0] for x in bounds), max(x[1] for x in bounds)],
                crossings=len(bounds))


def score(rows, sizes):
    pmu = all(r["cycles"] is not None for r in rows)
    key = "cycles" if pmu else "elapsed_ns"
    table = {(r["variant"], r["gap"], r["kib"], r["trial"]): r[key] / r["units"] for r in rows}
    variants = sorted({r["variant"] for r in rows})
    gaps = sorted({r["gap"] for r in rows})
    trials = sorted({r["trial"] for r in rows})
    hot, slow = sizes

    def values(v, g, size):
        return [table[v, g, size, t] for t in trials]

    base = median(values("nop", 0, slow))
    hot_base = median(values("nop", 0, hot))
    curves, edges, conclusions = [], {}, {}
    counts = [r for r in rows if r["instructions"] is not None]
    mismatch = any(abs(r["instructions"] - r["units"] * (r["gap"] + 2)) >= 1500 + r["units"] * 0.002
                   for r in counts)
    work_ok = not mismatch if len(counts) == len(rows) or mismatch else None
    for v in variants:
        edges[v] = []
        for g in gaps:
            pair = [values(v, g, size) for size in sizes]
            curves.append(dict(variant=v, gap=g, hot=median(pair[0]), slow=median(pair[1]),
                               slow_min=min(pair[1]), slow_max=max(pair[1])))
        for pos in range(1, len(gaps) - 1):
            lo, hi, hold = gaps[pos-1:pos+2]

            def change(t, end):
                def delta(name, size):
                    return table[name, end, size, t] - table[name, lo, size, t]
                diff = delta(v, slow) - delta(v, hot)
                if v != "nop":
                    diff -= delta("nop", slow) - delta("nop", hot)
                return diff

            jump = [change(t, hi) for t in trials]
            held = [change(t, hold) for t in trials]
            typical = median(jump)
            mad = median(abs(x - typical) for x in jump)
            threshold = max(base * 0.06, 3 * mad)
            above = sum(x > base * 0.03 and y > base * 0.03 for x, y in zip(jump, held))
            if (len(trials) >= 3 and base > hot_base * 2 and not mismatch and hi - lo <= 32 and
                    typical > threshold and median(held) > threshold and above >= (4 * len(trials) + 4) // 5):
                edges[v].append(dict(interval=[lo, hi], jump=typical, held=median(held), matched_trials=above))
        edges[v].sort(key=lambda e: -e["jump"])
    for v in variants:
        if "_" in v or v == "nop":
            continue
        # Require the strongest edge on both curves. A run with multiple similar
        # steps or a weak/noisy dilution control does not identify a capacity.
        full, half = edges[v], edges.get(v + "_half", [])
        supported = False
        if full and half:
            l, h = full[0]["interval"]
            dl, dh = half[0]["interval"]
            lower, upper = max(l, (dl + 1) // 2), min(h, (dh + 1) // 2)
            unique = all(len(e) == 1 or e[1]["jump"] < 0.75 * e[0]["jump"] for e in (full, half))
            supported = unique and lower < upper and dl >= h
        status = ("dilution_supported" if work_ok and pmu else "timing_only") if supported else "unresolved"
        conclusions[v] = dict(status=status,
                              first_slow_writes_open_closed=[lower, upper] if supported else None,
                              full_gap_edge=full[0]["interval"] if full else None,
                              half_gap_edge=half[0]["interval"] if half else None)
    transitions = {}
    if base > hot_base * 2 and not mismatch:
        transitions = {v: crossing(table, v, gaps, trials, hot, slow) for v in variants}
    return dict(unit=("core cycles" if pmu else "ns") + "/load", trials=len(trials),
                instructions_consistent=work_ok, instruction_samples=len(counts), pmu_complete=pmu,
                slow_hot_baseline_ratio=base / hot_base,
                curves=curves, candidate_edges=edges, inference=conclusions, transitions=transitions)


if __name__ == "__main__":
    import argparse
    import json
    from pathlib import Path
    parser = argparse.ArgumentParser(description="Rescore a completed PRF sweep from its original samples")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    manifest = json.loads((args.directory / "manifest.json").read_text())
    rows = [json.loads(line) for line in (args.directory / "samples.jsonl").read_text().splitlines()]
    expected = {(i, k, t) for i in range(len(manifest["cases"])) for k in manifest["sizes_kib"]
                for t in range(manifest["trials"])}
    if len(rows) != len(expected) or {(r["case"], r["kib"], r["trial"]) for r in rows} != expected:
        parser.error("incomplete or duplicate samples")
    print(json.dumps(score(rows, manifest["sizes_kib"]), indent=2, allow_nan=False))
