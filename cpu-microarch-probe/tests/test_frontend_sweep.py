"""Portable tests for the native AArch64 frontend sweep and offline scorer."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import frontend_sweep as fe


def fixture():
    jobs = [(7, 17, 1, 4, rel) for rel in (0, 1)]
    plan = dict(topology={"cpu": 1}, jobs=jobs, trials=3)
    rows = []
    for i, job in enumerate(jobs):
        steps, expected = fe.work(job)
        # Difference of medians would be zero here. Paired median is positive.
        for t, misses in enumerate(((1, 6, 7), (0, 6, 5))[i]):
            rows.append(
                dict(
                    id=i,
                    trial=t,
                    ok=True,
                    cpu=1,
                    steps=steps,
                    expected=expected,
                    faults=0,
                    cs=0,
                    sib=0,
                    other=0,
                    freq=[None, None],
                    ns=11,
                    running=10,
                    enabled=10,
                    cycles=steps,
                    inst_retired=expected + 37,
                    br_mis_pred_retired=misses,
                    l1i_cache_refill=0,
                    l1i_tlb_refill=0,
                    itlb_walk=0,
                )
            )
    return plan, rows


class FrontendTest(unittest.TestCase):
    def test_panels(self):
        for name in fe.PANELS:
            jobs = fe.cases(name)
            self.assertTrue(jobs)
            self.assertEqual(len(jobs), len(set(jobs)))
            for job in jobs:
                steps, inst = fe.work(job)
                self.assertGreaterEqual(inst, steps)
                self.assertGreater(steps, 0)
                self.assertTrue(fe.label(job)["mode"])

    def test_refinement(self):
        self.assertEqual(len(fe.cases("conflict", [4, 5, 6], 8)), 24)
        with self.assertRaises(ValueError):
            fe.cases("conflict", [4, 5], 0)
        for panel, axis in (
            ("gaps", [513]),
            ("packing", [11]),
            ("sets", [0]),
            ("thp", [1, 1]),
            ("itlb", [4]),
        ):
            with self.assertRaises(ValueError):
                fe.cases(panel, axis)

    def test_loop_counts(self):
        self.assertEqual(fe.work((2, 64, 4096, 0, 0)), (65536, 128 * 515 + 1))
        self.assertEqual(fe.work((5, 256, 16, 0, 0)), (65536, 256 * 1027 + 1))
        self.assertEqual(fe.work((8, 16, 2048, 0, 0)), (65536, 4096 * 17 + 1))
        self.assertEqual(fe.work((7, 17, 1, 0, 0)), (16384, 16384 * (1030 - 16) + 3))
        self.assertEqual(fe.work((7, 17, 3, 0, 5)), (16384, 16384 * 1031 + 8192 + 3))

    def test_reject_bad_samples(self):
        plan, rows = fixture()
        fe.score(plan, rows)
        for data in (rows[:-1], rows + rows[:1]):
            with self.assertRaises(ValueError):
                fe.score(plan, data)
        for key, val in (
            ("steps", 42),
            ("sib", 3),
            ("cs", 1),
            ("running", 7),
            ("inst_retired", 0),
            ("ok", False),
        ):
            with self.assertRaises(ValueError):
                fe.score(plan, [dict(rows[0], **{key: val})] + rows[1:])
        with self.assertRaises(ValueError):
            fe.paired(plan, rows[1:])

    def test_pair_before_aggregation(self):
        plan, rows = fixture()
        (item,) = fe.paired(plan, rows[::-1])
        self.assertEqual(item["avoided_per_input"], [1 / 16384, 0, 2 / 16384])
        self.assertEqual((item["source_pc"], item["target_pc"]), (12, 4116))
        for opt in (3, 7):
            plan["jobs"] = [(7, 17, 1, 4, r) for r in (opt - 1, opt)]
            self.assertEqual(fe.paired(plan, rows)[0]["target_pc"], 4124)


if __name__ == "__main__":
    unittest.main()
