#!/usr/bin/env python3
"""Measure representative or explicit CPU-pair half round-trip latency on Linux."""
import argparse
import csv
import itertools
import json
import os
import random
import statistics
import subprocess
import sys
from pathlib import Path

from platform_info import inventory
from probe import build, positive

RELATIONS = ("smt_siblings", "shared_llc_distinct_cores", "same_numa_distinct_llc",
             "same_socket_distinct_numa", "distinct_sockets", "unknown")


def cpulist(value):
    """Expand a Linux cpulist; an unavailable mask contributes no topology evidence."""
    if not value:
        return []
    if isinstance(value, list):
        return sorted(set(map(int, value)))
    ids = set()
    for term in value.split(","):
        edges = term.strip().split("-")
        if len(edges) > 2 or not all(n.isdigit() for n in edges):
            raise ValueError("invalid CPU list: " + value)
        lo, hi = int(edges[0]), int(edges[-1])
        if lo > hi:
            raise ValueError("reversed CPU range: " + term)
        ids.update(range(lo, hi + 1))
    return sorted(ids)


def describe(facts):
    cpus = {i: {"socket": None, "core": None, "node": None, "llc": None, "level": -1}
            for i in facts["allowed_cpus"]}
    for row in facts.get("cores", []):
        members = cpulist(row["siblings"])
        pkg, core = row["package"], row["core"]
        ident = ("siblings", *members) if members else None
        if ident is None and pkg not in (None, "-1") and core not in (None, "-1"):
            ident = ("reported_core", pkg, core)
        for i in members or [row["representative"]]:
            if i in cpus:
                cpus[i].update(socket=pkg if pkg != "-1" else None, core=ident, node=row["node"])
    for c in facts.get("caches", []):
        if c["kind"] not in ("Data", "Unified") or not c["shared"]:
            continue
        members = tuple(cpulist(c["shared"]))
        for i in members:
            if i in cpus and int(c["level"]) > cpus[i]["level"]:
                cpus[i].update(level=int(c["level"]), llc=members)
    return cpus


def relation(x, y):
    if x["core"] is not None and x["core"] == y["core"]:
        return "smt_siblings"
    if None not in (x["socket"], y["socket"]) and x["socket"] != y["socket"]:
        return "distinct_sockets"
    if x["socket"] is None or x["socket"] != y["socket"] or None in (x["core"], y["core"]):
        return "unknown"
    if x["node"] is not None and y["node"] is not None and x["node"] != y["node"]:
        return "same_socket_distinct_numa"
    if x["llc"] is not None and x["llc"] == y["llc"]:
        return "shared_llc_distinct_cores"
    if x["node"] is not None and x["node"] == y["node"] and None not in (x["llc"], y["llc"]):
        return "same_numa_distinct_llc"
    return "unknown"


def choose(cpus, anchor, per_class, seed, explicit=None):
    allowed = sorted(cpus) if explicit is None else sorted(explicit)
    if len(allowed) < 2 or any(cpu not in cpus for cpu in allowed):
        raise ValueError("choose at least two allowed logical CPUs; a single-CPU taskset hides the other domains")
    rng = random.Random(seed)
    counts = {name: 0 for name in RELATIONS}
    pools = {name: [] for name in RELATIONS}
    anchored = {name: [] for name in RELATIONS}
    if explicit is not None:
        pairs = []
        for a, b in itertools.combinations(allowed, 2):
            label = relation(cpus[a], cpus[b])
            counts[label] += 1
            pairs.append((a, b, label))
        return pairs, counts
    # Reservoirs bound memory even with hundreds of CPUs. Prefer one anchor
    # pair and then as many distinct endpoints as the relation permits.
    for a, b in itertools.combinations(allowed, 2):
        label = relation(cpus[a], cpus[b])
        counts[label] += 1
        if label == "unknown":
            continue
        if anchor in (a, b):
            anchored[label].append((a, b))
        pool = pools[label]
        limit = per_class * 8
        if len(pool) < limit:
            pool.append((a, b))
        else:
            pos = rng.randrange(counts[label])
            if pos < limit:
                pool[pos] = (a, b)
    pairs = []
    for label, pool in pools.items():
        selected = [rng.choice(anchored[label])] if anchored[label] else []
        rng.shuffle(pool)
        endpoints = {cpu for pair in selected for cpu in pair}
        for distinct in (True, False):
            for pair in pool:
                if len(selected) >= per_class:
                    break
                if pair not in selected and (not distinct or endpoints.isdisjoint(pair)):
                    selected.append(pair)
                    endpoints.update(pair)
        pairs.extend((a, b, label) for a, b in selected)
    if not pairs:
        raise ValueError("no topology-classified pairs; use --cpus for an explicit matrix with unknown domains")
    return pairs, counts


def summarize(rows):
    samples = {}
    for r in rows:
        key = (r["initiator"], r["responder"], r["relation"])
        samples.setdefault(key, []).append(r["elapsed_ns"] / r["units"])
    pairs = []
    by_class = {}
    for (a, b, kind), ns in sorted(samples.items()):
        center = statistics.median(ns)
        pairs.append(dict(initiator=a, responder=b, relation=kind, trials=len(ns),
                          median_ns=center, min_ns=min(ns), max_ns=max(ns)))
        if a < b:
            reverse = samples[b, a, kind]
            by_class.setdefault(kind, []).append((center + statistics.median(reverse)) / 2)
    classes = {k: dict(unordered_pairs=len(s), median_ns=statistics.median(s),
                       min_pair_ns=min(s), max_pair_ns=max(s)) for k, s in by_class.items()}
    return {"unit": "ns per handoff (half round trip)", "pairs": pairs, "classes": classes}


def one(exe, env, a, b, args, trial):
    cmd = [str(exe), "handoff", str(a), str(b), str(args.steps), str(args.seed + trial), "0", "64", "0", "default"]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=args.timeout,
                          preexec_fn=lambda: os.sched_setaffinity(0, {a}))
    if proc.returncode:
        raise RuntimeError("handoff %d -> %d: %s" % (a, b, proc.stderr.strip()))
    r = json.loads(proc.stdout)
    if r["units"] != 2 * args.steps or r["cpu_before"] != a or r["cpu_after"] != a or r["elapsed_ns"] <= 0:
        raise ValueError("handoff work, affinity or time mismatch")
    return r


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True, help="new output directory")
    p.add_argument("--cpu", type=int, help="preferred representative initiator; both roles are measured")
    p.add_argument("--cpus", help="explicit Linux CPU list such as 0,2,4-6: run each ordered pair")
    p.add_argument("--pairs-per-class", type=positive, default=2)
    p.add_argument("--trials", type=positive, default=5)
    p.add_argument("--steps", type=positive, default=65536, help="timed round trips per directed measurement")
    p.add_argument("--seed", type=int, default=950)
    p.add_argument("--timeout", type=positive, default=60)
    p.add_argument("--cxx")
    args = p.parse_args()
    if sys.platform != "linux":
        p.error("the matrix uses Linux affinity masks and sysfs topology")
    facts = inventory()
    cpus = describe(facts)
    anchor = args.cpu if args.cpu is not None else min(cpus)
    ids = cpulist(args.cpus) if args.cpus is not None else None
    if anchor not in cpus:
        p.error("anchor outside affinity mask")
    pairs, counts = choose(cpus, anchor, args.pairs_per_class, args.seed, ids)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=False)
    args.mode, args.save_binary = "handoff", None
    exe, env, toolchain = build(args, out)
    meta = dict(inventory=facts, preferred_anchor=anchor, selection="explicit" if ids is not None else "representative",
                cpu_topology=cpus, eligible_pairs=counts, selected_pairs=pairs, steps=args.steps, trials=args.trials,
                seed=args.seed, build=toolchain, memory_policy="inherited; exec on initiator; backing NUMA node unverified",
                role_placement="initiator checked before/after ROI; responder pin checked on entry and CPU checked before join")
    (out / "manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
    rng = random.Random(args.seed)
    rows = []
    with (out / "samples.jsonl").open("x") as raw:
        for t in range(args.trials):
            order = pairs[:]
            rng.shuffle(order)
            for a, b, kind in order:
                directions = [(a, b), (b, a)]
                rng.shuffle(directions)
                for first, second in directions:
                    row = one(exe, env, first, second, args, t)
                    row.update(trial=t, relation=kind, initiator=first, responder=second)
                    rows.append(row)
                    raw.write(json.dumps(row, allow_nan=False) + "\n")
                raw.flush()
    result = summarize(rows)
    matrix_cpus = sorted({cpu for a, b, _ in pairs for cpu in (a, b)})
    entries = {(r["initiator"], r["responder"]):r["median_ns"] for r in result["pairs"]}
    with (out / "matrix.csv").open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["initiator / responder", *matrix_cpus])
        for a in matrix_cpus:
            writer.writerow([a, *(entries.get((a, b), "") for b in matrix_cpus)])
    (out / "score.json").write_text(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(len(pairs), "CPU pairs;", len(rows), "measured windows;", out / "matrix.csv")


if __name__ == "__main__":
    main()
