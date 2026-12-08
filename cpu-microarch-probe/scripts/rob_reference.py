#!/usr/bin/env python3
"""Exercise the ROB inference on known finite allocation policies without a target CPU."""
import json

from rob import patterns
from rob_score import summarize


def both_loads_fit(gap, pattern, entries, group_width):
    # The first miss occupies one entry and holds commit; the next miss always
    # needs a separate entry. Adjacent identical fillers may share one entry.
    used, members, previous = 1, 0, None
    for i in range(gap):
        op = pattern[i % len(pattern)]
        if op != previous or members == group_width:
            used += 1
            members = 0
        previous = op
        members += 1
    return used + 1 <= entries


def check(entries, group_width):
    seq = patterns("aarch64", {})
    gaps = list(range(0, 257, 16))
    cases = [dict(variant=v, gap=g) for v in seq for g in gaps]
    m = dict(patterns=seq, cases=cases, sizes_kib=[8, 65536], trials=5, cpu=0, steps=4096)
    rows = []
    for case in cases:
        v, g = case["variant"], case["gap"]
        fits = both_loads_fit(g, seq[v], entries, group_width)
        for kib in m["sizes_kib"]:
            for t in range(m["trials"]):
                cost = (4 if kib == 8 else 100 if fits else 190) + g / 32 + (t - 2) / 4
                rows.append(dict(case, kib=kib, trial=t, cpu_before=0, cpu_after=0, units=8192,
                                 instructions=8192*(g+2), cycles=round(8192*cost)))
    scored = summarize(rows, m)
    expected = {}
    for v in ("no_write_interleaved", "no_write_grouped", "nop"):
        first = next(g for g in range(257) if not both_loads_fit(g, seq[v], entries, group_width))
        bracket = scored["effective_transitions"][v]["median_gap"]
        if not bracket or not bracket[0] < first <= bracket[1]:
            raise ValueError("known transition not bracketed: " + v)
        expected[v] = dict(first_blocked_gap=first, estimated_bracket=bracket)
    order = scored["pairs"][0]["status"]
    if (order == "order_sensitive") != (group_width > 1) or scored["physical_rob_entries"] is not None:
        raise ValueError("unexpected matched-order inference")
    return dict(entries=entries, maximum_identical_fillers_per_entry=group_width,
                curves=expected, matched_pair_status=order)


if __name__ == "__main__":
    print(json.dumps([check(96, width) for width in (1, 2)], indent=2))
