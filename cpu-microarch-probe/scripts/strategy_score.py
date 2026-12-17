"""Offline replay. Counts are per useful site/load, never conditional-miss probabilities."""
import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median


def check(test, reason):
    if not test:
        raise ValueError(reason)


def branch_residual(kind, case, row):
    """Retired branches outside the counted loop, including the surrounding timer calls."""
    per_site = {"direction": 1, "indirect": 2, "ras": 3}[kind]
    if case["mode"] in ("linked", "unrelated", "fixed_linked", "fixed_unrelated"):
        per_site += min(4, case["choices"].bit_length() - 1)
    expected = row["work"] * per_site + row["work"] // case["sites"]
    return row["events"]["br_retired"] - expected


def values(row):
    return dict(
        ns=row["ns"] / row["work"],
        **{k: v / row["work"] if v is not None else None for k, v in row["events"].items()},
    )


def summarize(rows):
    return {k: median(z) if None not in z else None for k in rows[0] for z in [[r[k] for r in rows]]}


def compare(left, right, name):
    """Subtract left from right within each trial, before taking any median."""
    diff = []
    for x, y in zip(left, right, strict=True):
        check(
            x["trial"] == y["trial"] and x["seed"] == y["seed"] and x["work"] == y["work"],
            "unmatched trial",
        )
        if name.startswith(("perm", "shift")) or name in (
            "hints",
            "hint_control",
            "net_linked",
            "grouping",
            "huge",
            "spread",
            "dense",
            "split",
            "split_groups",
            "huge_groups",
        ):
            check(x["targets"] == y["targets"], "different target/order")
        if name in ("hints", "hint_control", "pattern", "phase", "blocks"):
            check(x["value"] == y["value"], "unequal useful work")
        if name in ("linked_targets", "unrelated_targets"):
            check(x["hints"] == y["hints"], "different hint streams")
        if name.startswith(("perm", "shift")):
            check(x["sequence"] == y["sequence"], "different addresses in permission comparison")
        a, b = values(x), values(y)
        diff.append({k: b[k] - a[k] if a[k] is not None and b[k] is not None else None for k in a})
    result = summarize(diff)
    support = {k: sum(item[k] * m > 0 for item in diff) for k, m in result.items() if m is not None}
    return dict(delta=result, support=support)


def bracket(seq, field, flags):
    """First two consecutive positive points. Missing observations break a run."""
    edge = next((i for i in range(len(seq) - 1) if flags[i] and flags[i + 1]), None)
    if edge is None:
        return None
    return [seq[edge - 1][field] if edge and flags[edge - 1] is False else None, seq[edge][field]]


def excess(cmp, trials, threshold, scale=1):
    for event in ("br_mis_pred_retired", "branch_misses"):
        m = cmp["delta"].get(event)
        if m is not None:
            return (m * scale >= threshold if threshold > 0 else m * scale <= threshold) and cmp[
                "support"
            ][event] * 5 >= 4 * trials
    return None


def over(value, threshold):
    return None if value is None else value >= threshold


def infer(kind, points, trials):
    out = {}
    if kind == "direction":
        # Operational threshold, two consecutive periods, at least 80% of paired samples each.
        for n in sorted({p["sites"] for p in points}):
            seq = sorted([p for p in points if p["sites"] == n], key=lambda p: p["period"])
            tag = "blocks" if "blocks" in seq[0]["pairs"] else "pattern"
            hit = [excess(p["pairs"][tag], trials, 0.1) for p in seq]
            edge = bracket(seq, "period", hit)
            out[n] = dict(
                first_sustained_period=edge[1] if edge else None,
                prior_period=edge[0] if edge else None,
                comparison=tag,
                last_tested=seq[-1]["period"],
            )
    elif kind == "indirect":
        for n in sorted({p["sites"] for p in points}):
            seq = sorted([p for p in points if p["sites"] == n], key=lambda p: p["choices"])
            flags = [excess(p["pairs"]["targets"], trials, 0.10) for p in seq]
            hints = [p for p in seq if "hints" in p["pairs"]]
            out[n] = dict(
                cycle_excess_targets=bracket(seq, "choices", flags),
                beneficial_hint_counts=[
                    p["choices"] for p in hints if excess(p["pairs"]["hints"], trials, -0.1)
                ]
                if hints
                else None,
            )
    elif kind == "tlb":
        seq = sorted(points, key=lambda p: p["sites"])
        for mode in sorted({k for p in points for k in p["medians"]}):
            out[mode] = {}
            for event in ("l1d_tlb_refill", "dtlb_walk"):
                flags = [over(p["medians"].get(mode, {}).get(event), 0.10) for p in seq]
                out[mode][event + "_pages"] = bracket(seq, "sites", flags)
    elif kind in ("fetch", "ras"):
        for stride, offset in sorted({(p["stride"], p["offset"]) for p in points}):
            seq = sorted(
                [p for p in points if (p["stride"], p["offset"]) == (stride, offset)],
                key=lambda p: p["sites"],
            )
            key = f"{stride}B+{offset}"
            if kind == "ras":
                flags = [excess(p["pairs"]["depth"], trials, 0.5, p["sites"]) for p in seq]
                out[key] = dict(excess_misses_depth=bracket(seq, "sites", flags))
            else:
                out[key] = {}
                for mode, initial in seq[0]["medians"].items():
                    values = [p["medians"][mode] for p in seq]
                    base = initial["cycles"]
                    slow = [over(v["cycles"], 1.5 * base) for v in values] if base else []
                    refill = [over(v.get("l1i_cache_refill"), 0.1) for v in values]
                    out[key][mode] = dict(
                        slowdown_sites=bracket(seq, "sites", slow) if slow else None,
                        refill_sites=bracket(seq, "sites", refill),
                    )
    return out


def score(out):
    meta = json.loads((out / "manifest.json").read_bytes())
    for file in ("probe", "kernel.S", "strategy_table.h"):
        check(hashlib.sha256((out / file).read_bytes()).hexdigest() == meta["sha256"][file], file)
    kind, trials = meta["kind"], meta["trials"]
    rows = defaultdict(list)
    rejected = Counter()
    attempts = 0
    for line in (out / "samples.jsonl").read_text().splitlines():
        v = json.loads(line)
        attempts += 1
        i = v["index"]
        check(0 <= i < len(meta["cases"]) and v["trial"] == len(rows[i]), "invalid order")
        check(v["seed"] == ((meta["seed"] + 104729 * v["trial"]) % (2**32) or 1), "wrong seed")
        if v["rejected"]:
            rejected.update(v["rejected"])
            continue
        if v.get("unsupported"):
            check(kind == "tlb", "unexpected skipped case")
        else:
            cell = meta["cases"][i]
            if kind == "tlb":
                check(
                    v["mapping"] == (2048 if cell["id"] in (11, 12, 13) else 4)
                    and v["line"] == 64
                    and v["value"] == 1,
                    "translation layout or chain mismatch",
                )
            if kind in ("fetch", "ras"):
                check(v["value"] * cell["sites"] == v["work"], "loop count mismatch")
            if kind == "direction":
                check(
                    v["value"] * 2 == (0 if cell["mode"] == "zero" else v["work"]), "direction balance"
                )
            a, b = v["khz"]
            check(not (a and b) or abs(b / a - 1) <= 0.02, "frequency change")
            check(
                v["cpu"] == [meta["topology"]["cpu"]] * 2
                and not v["switches"]
                and not v["faults"]
                and not v["sibling_ns"],
                "contaminated window",
            )
            check(v["work"] == meta["cases"][i]["work"] > 0, "work mismatch")
            if meta.get("quiet_l3"):
                check(v["shared_ns"] == 0 and v["sibling_ns"] == 0, "active L3 peers")
            check(set(v["events"]) == set(meta["events"]), "wrong PMU columns")
            bound = meta.get("branch_overhead_limit")
            if bound is not None:
                check(0 <= branch_residual(kind, cell, v) <= bound, "retired branch discrepancy")
            if meta.get("require_pmu"):
                check(all(x is not None for x in v["events"].values()), "missing required PMU")
            if any(val is not None for val in v["events"].values()):
                check(v["enabled"] == v["running"] > 0, "PMU multiplexing")
        rows[i].append(v)
    measures = defaultdict(dict)
    unavailable = []
    for i, cell in enumerate(meta["cases"]):
        check(len(rows[i]) == trials, "missing repeats")
        if any(v.get("unsupported") for v in rows[i]):
            unavailable.append(cell)
            continue
        key = tuple(cell[k] for k in ("sites", "period", "choices", "work", "stride", "offset"))
        measures[key][cell["mode"]] = rows[i]
    pair_map = {
        "direction": {
            "pattern": ("alternate", "shuffle"),
            "blocks": ("blocks", "shuffle"),
            "phase": ("phase", "alternate"),
        },
        "tlb": {
            "dense": ("compact", "dense"),
            "grouping": ("column", "groups"),
            "spread": ("dense", "stride4"),
            "huge": ("huge", "dense"),
            "split": ("huge", "split"),
            "split_groups": ("split_column", "split_groups"),
            "huge_groups": ("huge_column", "huge_groups"),
        },
        "fetch": {"conditional": ("jump", "cond"), "mixed": ("jump", "mix")},
        "ras": {"depth": ("flat", "nested")},
        "indirect": {
            "targets": ("fixed", "cycle"),
            "randomness": ("cycle", "random"),
            "hints": ("unrelated", "linked"),
            "hint_control": ("fixed_unrelated", "fixed_linked"),
            "linked_targets": ("fixed_linked", "linked"),
            "unrelated_targets": ("fixed_unrelated", "unrelated"),
            "net_linked": ("random", "linked"),
        },
    }
    pair_map["tlb"].update({f"perm{g}": ("split", f"perm{g}") for g in (1, 2, 4, 8, 16, 32)})
    pair_map["tlb"]["perm4_vs_2"] = ("perm2", "perm4")
    for mode in ("shift4_1", "shift4_2", "shift4_3", "shift8_2"):
        pair_map["tlb"][mode] = (f"perm{mode[5]}", mode)
    points = []
    for (n, p, t, w, s, o), group in measures.items():
        data = {name: summarize(list(map(values, records))) for name, records in group.items()}
        pairs = {
            tag: compare(group[a], group[b], tag)
            for tag, (a, b) in pair_map[kind].items()
            if a in group and b in group
        }
        points.append(
            dict(sites=n, period=p, choices=t, work=w, stride=s, offset=o, medians=data, pairs=pairs)
        )
    return dict(
        summary=dict(
            kind=kind,
            attempts=attempts,
            rejected=dict(rejected),
            trials=trials,
            cases=len(meta["cases"]),
            unavailable=len(unavailable),
            inference=infer(kind, points, trials),
        ),
        points=points,
        unavailable=unavailable,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(score(parser.parse_args().folder), indent=2, allow_nan=False))
