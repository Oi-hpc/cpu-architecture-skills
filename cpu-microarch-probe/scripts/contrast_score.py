"""Recompute accepted samples without replacing a failed pair."""
import json
from pathlib import Path
from statistics import median


def rows(root):
    plan = json.loads((root / "plan.json").read_text())
    seen = set()
    for record in (root / "samples.jsonl").read_text().splitlines():
        r = json.loads(record)
        if r["invalid"]:
            continue
        if not (
            r["enabled"] == r["running"] > 0
            and r["cycles"]
            and r["work"]
            and r["start"] == r["end"] == plan["cpu"]
            and not (r["cs"] or r["faults"] or r["sibling_ns"])
        ):
            raise ValueError(r)
        key = (r["panel"], r["case"], r["trial"])
        if key in seen:
            raise ValueError(key)
        seen.add(key)
        yield r


def summarize(root):
    plan = json.loads((root / "plan.json").read_text())
    data = {p + "/" + k: [] for p, v in plan["panels"].items() for k in v["jobs"]}
    for r in rows(root):
        data[r["panel"] + "/" + r["case"]].append(r)
    summary = {}
    for key, samples in data.items():
        out = summary[key] = {"count": len(samples)}
        if not samples:
            continue
        for field in ("work", "hash", "result"):
            if len({r[field] for r in samples}) != 1:
                raise ValueError((key, field))
            out[field] = samples[0][field]
        counters = plan["panels"][key.split("/")[0]]["pmu"]
        for c in ("cycles", "inst", "ns", *counters, *(["ticks"] if "ticks" in samples[0] else [])):
            vals = [r[c] / r["work"] for r in samples]
            out[c] = [min(vals), median(vals), max(vals)]
    return summary


def contrasts(summary):
    """Conservative derived comparisons. All ratios are from per-case medians."""
    from contrast_cache import cache_cases, classify

    result = {}

    def ready(name, key):
        return summary.get(name, {}).get("count", 0) >= 5 and key in summary[name]

    if all(ready("cache/" + k, "l1d_cache_refill") for k in cache_cases(1)):
        measured = {k: summary["cache/" + k]["l1d_cache_refill"][1] for k in cache_cases(1)}
        result["replacement"] = classify(measured)
    for name, v in summary.items():
        if not ready(name, "cycles"):
            continue
        if "-random-" in name:
            ref = name.replace("-random-", "-alternating-")
            field = "br_mis_pred_retired" if "br_mis_pred_retired" in v else "misses"
            if not ready(ref, field) or not ready(name, field):
                continue
            delta = v[field][1] - summary[ref][field][1]
            result[name] = {
                "delta_misses_per_input": delta,
                "exposed_cycles_per_extra_miss": (v["cycles"][1] - summary[ref]["cycles"][1])
                / delta
                if delta > 0.05 and v[field][0] > summary[ref][field][2]
                else None,
            }
        if "-gap-" in name:
            ref = name.replace("-gap-", "-whole-")
            if not ready(ref, "cycles"):
                continue
            result[name] = {"cycle_ratio": v["cycles"][1] / summary[ref]["cycles"][1]}
            for counter in ("inst", "l1d_cache_refill", "l2d_cache_refill"):
                if ready(name, counter) and ready(ref, counter):
                    result[name]["delta_" + counter] = v[counter][1] - summary[ref][counter][1]
        if name.startswith("mix/") and name.endswith("-2"):
            a, b = name[:-1] + "0", name[:-1] + "4"
            if ready(a, "cycles") and ready(b, "cycles"):
                x, y = summary[a]["cycles"][1], summary[b]["cycles"][1]
                result[name] = {
                    "op_per_cycle": 1 / v["cycles"][1],
                    "serial_reference": 2 / (x + y),
                    "overlap_reference": 2 / max(x, y),
                }
    return result


if __name__ == "__main__":
    import sys

    print(json.dumps(summarize(Path(sys.argv[1])), indent=2))
