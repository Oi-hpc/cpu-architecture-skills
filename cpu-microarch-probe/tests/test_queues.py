"""Generator invariants and rejection of misleading queue timing steps."""
from collections import Counter
from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from queues_asm import kernel, mlp, FIXED, LANES, exports
from queues_score import crossing, local_steps, score


class TestQueues(unittest.TestCase):
    def test_same_work(self):
        for name, n in FIXED.items():
            lengths = set()
            for gap in (0, 4, 17, n):
                early, t = kernel(name, gap)
                late, t2 = kernel(name.replace("_fixed", "_late"), gap)
                lengths.add(t)
                self.assertEqual(t, t2)
                self.assertEqual(Counter(early), Counter(late))
                self.assertEqual(early == late, gap in (0, n))
            self.assertEqual(len(lengths), 1)
        ops, _ = kernel("vecmul_fixed", 44)
        self.assertEqual(sum(op.startswith("mul v") for op in ops), 104)
        ops, t = kernel("mix_wait", 34)
        self.assertEqual(sum(op.startswith("str ") for op in ops), 17)
        self.assertEqual(sum(op.startswith("ldr ") for op in ops), 19)
        self.assertEqual(t, 42)

    def test_chains_and_preservation(self):
        for k in LANES:
            ops, t, u = mlp(k)
            self.assertEqual(192000 % (k * u), 0)
            self.assertEqual(t, k * u + 2)
            self.assertEqual(sum("uxtw" in op for op in ops), k * u)
            self.assertEqual(sum(op.startswith("str w") for op in ops), k)
            self.assertEqual(sum(op.startswith("str x") for op in ops), max(k - 14, 0))
            self.assertFalse(any("18," in op for op in ops))

    def test_fail_closed(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "author").mkdir()
            (root / "author/full-FaddNsq.s").write_text("ret")
            with self.assertRaises(ValueError):
                list(exports(root, [0]))
            plan = dict(
                options=dict(cpu=1, steps=10, trials=3),
                cases=[dict(name="nop", gap=0, unroll=0, trip=6)],
                pmu={},
            )
            (root / "plan.json").write_text(json.dumps(plan))
            (root / "raw.jsonl").write_text("")
            with self.assertRaises(ValueError):
                score(root)
            row = dict(idx=0, kind="hot", trial=0, invalid=[], steps=10, inst=600, overhead=1)
            (root / "raw.jsonl").write_text(json.dumps(row))
            with self.assertRaises(ValueError):
                score(root)

    def test_ambiguity(self):
        def point(c, h=30):
            return {i: (c, h) for i in range(7)}

        self.assertEqual(local_steps({0: point(100), 8: point(160), 16: point(100)}, 5), [])
        c = {0: point(100), 8: point(160), 16: point(166), 24: point(250), 32: point(255)}
        self.assertEqual([x["flag"] for x in local_steps(c, 5)], ["onset", "candidate"])
        c[24] = point(250, 50)
        self.assertEqual(local_steps(c, 5)[1]["flag"], "hot_change")
        c[32] = {}
        self.assertEqual(len(local_steps(c, 5)), 1)
        self.assertIsNone(crossing([(0, [1] * 7), (8, [1.6] * 7), (16, [1] * 7)], 1.35))
        self.assertEqual(crossing([(0, [1] * 7), (8, [1.6] * 7), (16, [1.5] * 7)], 1.35), [0, 8])
