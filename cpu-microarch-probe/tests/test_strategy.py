"""Portable checks for the strategy sweeps, without requiring a Linux PMU."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from strategy_asm import cases, generate
from strategy_score import bracket, branch_residual, compare, infer


class Sink:
    def __init__(self):
        self.files = {}

    def __truediv__(self, name):
        return SimpleNamespace(write_text=lambda content, **kw: self.files.update({name: content}))


def options(**kwargs):
    args = dict(
        sites="4",
        periods="8,16",
        targets="2,4",
        work=65536,
        indirect_period=4096,
        max_pattern=65536,
        branch_offset=16,
        cycle_only=False,
        offsets="0,64",
        strides="8,64",
        depths="1,16",
        call_strides="16,64",
        pages="128,129",
        pte_groups=False,
        base_only=False,
    )
    return SimpleNamespace(**{**args, **kwargs})


def observation(i, cycles):
    return dict(
        work=1,
        seed=i,
        trial=i,
        value=3,
        sequence=22,
        targets=18,
        hints=1,
        events={"cycles": cycles},
        ns=1,
    )


class TestStrategy(unittest.TestCase):
    def test_generation(self):
        for arch in ("x86_64", "aarch64"):
            for kind in ("direction", "indirect", "tlb", "fetch", "ras"):
                cells = cases(kind, options())
                out = Sink()
                generate(out, arch, kind, cells)
                self.assertEqual(set(out.files), {"kernel.S", "strategy_table.h"})
                for c in cells:
                    self.assertEqual(c["work"] % (c["sites"] * (c["period"] or 1)), 0)
                    if kind == "tlb":
                        self.assertEqual(c["work"] % 16, 0)
                if kind == "direction":
                    self.assertEqual(len({c["id"] for c in cells}), 1)
                if kind == "indirect":
                    self.assertEqual(
                        len(
                            {
                                c["id"]
                                for c in cells
                                if c["choices"] == 4
                                and c["mode"]
                                in ("linked", "unrelated", "fixed_linked", "fixed_unrelated")
                            }
                        ),
                        1,
                    )

    def test_odd_cycles_without_hints(self):
        cells = cases("indirect", options(targets="31,32,33", cycle_only=True))
        self.assertEqual({c["mode"] for c in cells}, {"fixed", "cycle"})
        pts = [
            dict(
                sites=4,
                choices=k,
                pairs={
                    "targets": dict(delta={"br_mis_pred_retired": v}, support={"br_mis_pred_retired": 5})
                },
            )
            for k, v in [(31, 0), (32, 0.2), (33, 0.3)]
        ]
        result = infer("indirect", pts, 5)[4]
        self.assertEqual(result["cycle_excess_targets"], [31, 32])
        self.assertIsNone(result["beneficial_hint_counts"])

    def test_no_single_point_or_missing_counter_inference(self):
        self.assertIsNone(bracket([{}, {}, {}], "n", [True, None, True]))
        result = infer("tlb", [dict(sites=128, medians={"dense": {"dtlb_read_miss": 1}})], 5)
        self.assertIsNone(result["dense"]["dtlb_walk_pages"])

    def test_compare_trials_before_median(self):
        a = [observation(i, x) for i, x in enumerate([1, 10, 20])]
        b = [observation(i, x) for i, x in enumerate([9, 10, 28])]
        self.assertEqual(compare(a, b, "hints")["delta"]["cycles"], 8)
        for key, kind in [
            ("targets", "hints"),
            ("value", "hints"),
            ("sequence", "shift4_2"),
            ("hints", "linked_targets"),
            ("seed", "depth"),
        ]:
            altered = [{**b[0], key: 99}, *b[1:]]
            with self.assertRaises(ValueError):
                compare(a, altered, kind)

    def test_limits(self):
        for kind, opts in [
            ("indirect", options(targets="3")),
            ("direction", options(periods="3")),
            ("tlb", options(pte_groups=True, base_only=True)),
            ("fetch", options(strides="12")),
            ("ras", options(call_strides="8")),
        ]:
            with self.assertRaises(ValueError):
                cases(kind, opts)

    def test_retired_branches(self):
        cell = dict(mode="fixed_linked", sites=4, choices=4)
        row = dict(events={"br_retired": 4 * 100 + 25 + 49}, work=100)
        self.assertEqual(branch_residual("indirect", cell, row), 49)


if __name__ == "__main__":
    unittest.main()
