from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import page_pairs
import review_probe
from queues_asm import DEFAULT_VARIANTS, MIXES, emit, kernel


class Pressure(unittest.TestCase):
    def test_orders(self):
        for n in (64,80,96,104):
            for k in (0,19,n):
                forms=[kernel(f"fp_{n}_{s}",k) for s in ("head","even","tail")]
                for body,trip in forms:
                    self.assertEqual(Counter(body),Counter(forms[0][0]))
                    self.assertEqual(trip,n+7)
                    self.assertEqual(body.count("fadd s2,s1,s3"),k)
                    self.assertEqual(body.count("fadd s4,s3,s3"),n-k)

    def test_write_counts(self):
        self.assertEqual(Counter(MIXES["xvpc"]),Counter(MIXES["vxpc"]))
        self.assertEqual(Counter(MIXES["xvpc_pad"]),Counter(MIXES["xvpc"]+"nnn"))
        self.assertFalse(set(DEFAULT_VARIANTS)&set(MIXES))
        with TemporaryDirectory() as t:
            path=Path(t)
            emit(path,[0,8],streams=False)
            self.assertNotIn("+sve",(path/"kernels.S").read_text())
            emit(path,[0,8],["xvp"],streams=False)
            self.assertIn("+sve",(path/"kernels.S").read_text())

    def test_issue(self):
        with TemporaryDirectory() as t:
            tasks,jobs=review_probe.kernels(Path(t),["ports","gradient"],False)
            self.assertEqual(len(jobs),181)
            for i,mode,p,_,_ in jobs:
                self.assertEqual(tasks[i]["trip"],194)
                if mode=="tiny":
                    self.assertIn(tasks[p]["name"],("add_peer","vfma_peer"))
                    self.assertEqual(tasks[p]["work"],192)
            text=(Path(t)/"review.S").read_text()
            self.assertNotIn("x18,",text)
            self.assertNotIn("v8.",text)

    def test_grid(self):
        for huge,zoom in [(False,False),(False,True),(True,False)]:
            cases=page_pairs.cases(huge,zoom)
            self.assertEqual(len(set(cases)),len(cases))
            for n,s,m in cases:
                self.assertLess((n-1)*s,128 if huge else 65536)
                if m==2:
                    self.assertIn((n,s,1),cases)

    def test_replay(self):
        plan=dict(topology={"cpu":0},jobs=[(128,1,0)],trials=3)
        rows=[dict(id=0,trial=i,steps=65536,ok=True,cpu=0,faults=0,cs=0,sib=0,
                   enabled=1,running=1,ns=2,other=0,freq=[None,None],
                   **dict.fromkeys(page_pairs.NAMES,65536)) for i in range(3)]
        self.assertEqual(page_pairs.score(plan,rows)[0]["cycles"],[1,1,1])
        with self.assertRaises(ValueError):
            page_pairs.score(plan,rows+rows)
        rows[1]["running"]=0
        with self.assertRaises(ValueError):
            page_pairs.score(plan,rows)
