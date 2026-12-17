"""Small distinguishing experiments for three deterministic four-way policies.
Names identify lines in a private working set. Model uses a full cache before A.
PLRU assumes binary-tree replacement on each miss and MRU update on each hit.
"""
from itertools import product


def survivors(prefix, policy):
    ways = [None] * 4
    bits = [0, 0, 0]
    order = []
    for line in prefix:
        if line in ways:
            way = ways.index(line)
            if policy == "lru":
                order.remove(way)
                order.append(way)
        else:
            if policy == "tree":
                side = bits[0]
                way = 2 * side + bits[1 + side]
            else:
                way = order.pop(0) if len(order) == 4 else len(order)
                order.append(way)
            ways[way] = line
        if policy == "tree":
            bits[0] = 1 - way // 2
            bits[1 + way // 2] = 1 - way % 2
    return set(ways)


def predictions(prefix):
    return {
        policy: next(iter(set("ABCDE") - survivors(prefix + "E", policy)))
        for policy in ("fifo", "lru", "tree")
    }


def design():
    patterns = ["ABCD"]
    seen = set()
    for length in (1, 2, 3):
        for hits in product("ABCD", repeat=length):
            p = "ABCD" + "".join(hits)
            key = tuple(predictions(p).values())
            if len(set(key)) > 1 and key not in seen:
                patterns.append(p)
                seen.add(key)
    return patterns


def cache_cases(seed):
    jobs = {}
    for pattern in design():
        word = 0
        for ch in pattern[4:]:
            word = word * 8 + ord(ch) - 64
        for target in "ABCDEF":
            jobs[pattern + "E-" + target] = [4, 128, word, ord(target) - 65, 16, seed]
    return jobs


def classify(table):
    """table maps each case ID to raw refills (or simulated misses) per trace.
    Do not force a deterministic answer for ambiguous/noisy observations."""
    results = {}
    for prefix in design():
        d = {line: table[prefix + "E-" + line] for line in "ABCDEF"}
        span = d["F"] - d["E"]
        gap = {line: d[line] - d["E"] for line in "ABCD"}
        votes = [line for line in "ABCD" if gap[line] > 0.7]
        strict = (
            0.7 <= span <= 1.3
            and len(votes) == 1
            and all(abs(delta - int(line in votes)) <= 0.3 for line, delta in gap.items())
        )
        best = max(gap, key=gap.get)
        results[prefix] = dict(
            predictions=predictions(prefix),
            span=span,
            contrast=gap,
            observed=best if strict else None,
            highest=best,
        )
    return results


if __name__ == "__main__":
    import json
    import sys
    from pathlib import Path
    from contrast_score import summarize

    stats = summarize(Path(sys.argv[1]))
    data = {
        key.split("/")[1]: r["l1d_cache_refill"][1]
        for key, r in stats.items()
        if key.startswith("cache/") and r["count"] >= 5 and "l1d_cache_refill" in r
    }
    if set(data) != set(cache_cases(1)):
        raise SystemExit("require all 72 cases with >=5 valid L1D refill samples each")
    print(json.dumps(classify(data), indent=2))
