"""Synthetic-only checks, no CPU or third-party source required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import branchhist as bh


def log():
    lines = []
    for n in bh.SITES:
        for p in bh.PERIODS:
            lines.extend(
                [f"Testing branch count {n} history length {p}", f"{p}, 1.0, 2.0"]
            )
    for title, x in [("Random:", 1), ("Predictable:", 2)]:
        lines += [title, "x," + ",".join(map(str, bh.PERIODS))]
        lines += [str(n) + f",{x}" * len(bh.PERIODS) for n in bh.SITES]
    return "\n".join(lines)


class TestBranchhist(unittest.TestCase):
    def test_stock_contract(self):
        text = log()
        rows = bh.stock(text)
        self.assertEqual(len(rows), 300)
        self.assertEqual(rows[512, 24567], (1.0, 2.0))
        for broken in (
            text.replace("1.0, 2.0", "9.0, 2.0", 1),
            text.replace("24567", "24576"),
            text[:-4],
        ):
            with self.assertRaises(ValueError):
                bh.stock(broken)

    def test_counts(self):
        rows = bh.plan([2, 512], [6144, 16384], [4, 16, 1024])
        self.assertTrue(
            all(r["sites"] * r["period"] * r["laps"] >= 262144 for r in rows)
        )
        self.assertEqual(len(bh.order_plan(rows, [1024])), 8)
        with self.assertRaises(ValueError):
            bh.plan([4], [12], [4])

    def test_pc_and_instruction(self):
        text = "0001 <fn>:\n  1: 00000001\tnop\n  5: d65f03c0\tret\n"
        self.assertEqual(bh.hot_code(text, "fn"), [(1, "00000001"), (5, "d65f03c0")])
        with self.assertRaises(ValueError):
            bh.hot_code(text.replace("d65f03c0", "d65f03c1"), "fn")

    def test_paired_replay(self):
        cells = bh.order_plan(bh.plan([2], [16], [4]), [4])
        manifest = dict(
            cells=cells,
            seed=1,
            topology={"cpu": 0},
            trials=1,
            final_guard=True,
            stream_check=True,
        )
        work = 16 * cells[0]["laps"]
        row = dict(
            index=0,
            trial=0,
            seed=200015,
            cpu=[0, 0],
            hash=1,
            actual=1,
            zeros=8,
            check=work // 2,
            ns=1000,
            sibling_ns=0,
            shared_ns=0,
            final_sibling_ns=0,
            khz=[None, None],
            faults=0,
            switches=0,
            enabled=10,
            running=10,
            envelope_ns=10000,
            events=dict(
                inst=4 * work + work // 2 + 3 * work,
                br_retired=work + work // 2,
                br_mis_pred_retired=0,
                cycles=work,
            ),
            rejected=[],
        )
        reverse = dict(row, index=1, actual=2)
        self.assertEqual(len(bh.analyze(manifest, [row, reverse])[0]), 2)
        for bad in (
            dict(hash=3),
            dict(actual=1),
            dict(final_sibling_ns=1),
            dict(check=1),
            dict(running=5),
            dict(events={**row["events"], "inst": 0}),
        ):
            with self.assertRaises(ValueError):
                bh.analyze(manifest, [row, dict(reverse, **bad)])
        with self.assertRaises(ValueError):
            bh.analyze(manifest, [row])


if __name__ == "__main__":
    unittest.main()
