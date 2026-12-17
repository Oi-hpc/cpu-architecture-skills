"""Rebuild queue pressure curves and conservative timing brackets from raw samples."""
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from statistics import median
import sys


def crossing(points, threshold):
    """Require two adjacent sustained observations, and a resolved predecessor."""
    for i in range(1, len(points) - 1):
        prev, cur, nxt = points[i - 1 : i + 2]
        if any(not p[1] for p in (prev, cur, nxt)):
            continue
        if median(prev[1]) < threshold and all(
            sum(v >= threshold for v in vs) * 5 >= 4 * len(vs) for _, vs in (cur, nxt)
        ):
            return [prev[0], cur[0]]
    return None


def local_steps(curve, need):
    """Find persistent adjacent steps. Retain the first nonzero gap as a warning."""
    steps = []
    keys = sorted(curve)
    for i in range(1, len(keys) - 1):
        lo, hi, nxt = keys[i - 1 : i + 2]
        a, b, c = (curve[k] for k in (lo, hi, nxt))
        ids = a.keys() & b.keys() & c.keys()
        if len(ids) < need:
            continue

        def center(samples, idx):
            return median(samples[t][idx] for t in ids)

        before = center(a, 0)
        if before < 2 * center(a, 1):
            continue
        ratio = min(center(b, 0), center(c, 0)) / before
        voters = sum(min(b[t][0], c[t][0]) >= 1.15 * a[t][0] for t in ids)
        if ratio >= 1.20 and 3 * voters >= 2 * len(ids):
            hot = center(b, 1) / center(a, 1)
            flag = "onset" if lo == 0 else "hot_change" if hot > 1.15 else "candidate"
            steps.append(
                dict(
                    interval=[lo, hi],
                    ratio=ratio,
                    hot_ratio=hot,
                    agree=voters,
                    pairs=len(ids),
                    flag=flag,
                )
            )
    return steps


def score(out):
    plan = json.loads((out / "plan.json").read_text())
    trials = plan["options"]["trials"]
    samples = defaultdict(dict)
    invalid = Counter()
    attempts = set()
    for line in (out / "raw.jsonl").read_text().splitlines():
        r = json.loads(line)
        key = (r["idx"], r["kind"], r["trial"])
        if not (
            0 <= key[0] < len(plan["cases"]) and key[1] in ("hot", "slow") and 0 <= key[2] < trials
        ):
            raise ValueError("sample outside plan")
        attempts.add(key)
        if r["invalid"]:
            invalid.update(r["invalid"])
            continue
        bucket = samples[key[:2]]
        if r["trial"] in bucket:
            raise ValueError("duplicate trial")
        case = plan["cases"][r["idx"]]
        count = (
            192000 // (case["gap"] * case["unroll"]) if case["unroll"] else plan["options"]["steps"]
        )
        if (
            r["steps"] != count
            or r["inst"] - count * case["trip"] != r["overhead"]
            or not 0 <= r["overhead"] <= 256
            or not r["cycles"]
            or not r["running"]
            or r["enabled"] != r["running"]
            or r["cs"]
            or r["faults"]
            or r["start"] != plan["options"]["cpu"]
            or r["end"] != r["start"]
            or r["sibling_ns"]
            or r["other_ns"] > max(120000, r["ns"] // 5)
        ):
            raise ValueError("inconsistent accepted row")
        bucket[r["trial"]] = r
    if len(attempts) != len(plan["cases"]) * trials * 2:
        raise ValueError("incomplete sweep")
    grouped = defaultdict(dict)
    rows = []
    need = max(3, (trials * 2 + 2) // 3)
    for i, c in enumerate(plan["cases"]):
        name, g = c["name"], c["gap"]
        hot, slow = samples[i, "hot"], samples[i, "slow"]
        valid = hot.keys() & slow.keys()

        def cost(r, what="cycles"):
            return r[what] / (r["steps"] * (g * c["unroll"] or 1))

        s = [cost(slow[t]) for t in valid]
        h = [cost(hot[t]) for t in valid]
        fields = dict(
            name=name,
            gap=g,
            n=len(valid),
            unit="load" if c["unroll"] else "pair",
            hot=median(h) if h else None,
            slow=median(s) if s else None,
            low=min(s, default=None),
            high=max(s, default=None),
        )
        for event in plan["pmu"]:
            fields[event] = median(cost(slow[t], event) for t in valid) if valid else None
        rows.append(fields)
        grouped[name][g] = (
            {t: (cost(slow[t]), cost(hot[t])) for t in valid} if len(valid) >= need else {}
        )
    findings = {}
    local = {}
    for name, curve in grouped.items():
        if name == "mlp":
            continue
        local[name] = local_steps(curve, need)
        pts, delta = [], []
        for g, items in sorted(curve.items()):
            baseline = curve[0]
            paired = baseline.keys() & items.keys()
            paired = [t for t in paired if baseline[t][0] > 2 * baseline[t][1]]
            if len(paired) < need:
                paired = []
            pts.append((g, [items[t][0] / baseline[t][0] for t in paired]))
            delta.append(
                (
                    g,
                    [
                        (items[t][0] - items[t][1]) / (baseline[t][0] - baseline[t][1])
                        for t in paired
                    ],
                )
            )
        findings[name] = dict(
            slow_150=crossing(pts, 1.5),
            slow_135=crossing(pts, 1.35),
            excess_135=crossing(delta, 1.35),
        )
    summary = dict(
        unit="open-closed gap in instructions; Nsq, fp_*, _fixed and _late use dependent count",
        cpu=plan["options"]["cpu"],
        trials=trials,
        minimum_pairs=need,
        accepted=sum(map(len, samples.values())),
        invalid_reasons=invalid,
        sparse=[(r["name"], r["gap"]) for r in rows if r["n"] < need],
        brackets=findings,
        steps=local,
        mlp=[r for r in rows if r["name"] == "mlp"],
    )
    with (out / "curves.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    (out / "score.json").write_text(json.dumps(summary, indent=2, allow_nan=False) + "\n")
    md = [
        "# Queue pressure",
        "",
        f"CPU {summary['cpu']}, {trials} trials, at least {need} pairs per point.",
        "Intervals are (lower, upper] in fillers or dependent operations for Nsq, fp_*, _fixed and _late.",
        "A dash means insufficient evidence. These are timing transitions, not physical depths.",
        "",
        "| Kernel | Slow ×1.50 | Slow ×1.35 | (Slow − hot) ×1.35 |",
        "|---|---|---|---|",
    ]
    for name, item in findings.items():
        md.append(
            "| "
            + name
            + " | "
            + " | ".join(f"({b[0]}, {b[1]}]" if b else "–" for b in item.values())
            + " |"
        )
    md.extend(["", "| Kernel | Local step | Flag | Agree |", "|---|---|---|---|"])
    for name, steps in local.items():
        for step in steps:
            lo, hi = step["interval"]
            md.append(
                f"| {name} | ({lo}, {hi}] | {step['flag']} | {step['agree']}/{step['pairs']} |"
            )
    if summary["mlp"]:
        md.extend(["", "| Streams | Slow cycles/load | Pairs |", "|---|---|---|"])
        for r in summary["mlp"]:
            cost = f"{r['slow']:.2f}" if r["n"] >= need else "–"
            md.append(f"| {r['gap']} | {cost} | {r['n']} |")
    (out / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    score(Path(sys.argv[1]))
