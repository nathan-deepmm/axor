import json
import unittest
from io import StringIO
from pathlib import Path

from model import Market
from replay import replay
from stress import read_marks, screen


class PublishedExamples(unittest.TestCase):
    def test_coupon(self):
        path = Path(__file__).resolve().parents[1] / 'examples' / 'coupon.json'
        snapshots = replay(json.loads(path.read_text()))
        self.assertEqual(snapshots[3]['seats'], {'Maya': [497, 3], 'Ben': [197, 3]})
        self.assertEqual(snapshots[7]['escrow'], 15)
        self.assertEqual(snapshots[7]['cash']['Maya'], 488)
        self.assertEqual(snapshots[7]['cash']['Ben'], 184)
        self.assertEqual(snapshots[-1]['withdrawn'], {'Maya': 494, 'Ben': 193})
        self.assertEqual(snapshots[-1]['cash'], {'sponsor': 13, 'relay': 7, 'backup': 7})

    def test_at_cap_vs_beyond_cap_and_no_renewal(self):
        for close, gap in [(124, 0), (125, 0), (140, 15)]:
            result = screen(86400, [100, close], 1, 2500)
            self.assertEqual(result['maxUnpaid'], gap)
            self.assertEqual(result['noRematch'], 1)
        self.assertEqual(screen(86400, [100, 100], 1, 2500)['noRematch'], 0)

    def test_gaps_are_not_fill_forward(self):
        grid, prices = read_marks(StringIO('second,price\n1,100\n61,\n121,0\n'))
        self.assertEqual(screen(grid, prices, 1, 2500)['missing'], 2)
        self.assertEqual(screen(grid, prices, 2, 2500)['tested'], 1)
        for data in ['0,9\n0,10','0,9\n100,10\n250,13','1,2.1\n2,3','1,-1\n2,3']:
            with self.assertRaises(ValueError):
                read_marks(StringIO('second,price\n'+data))

    def test_bond_uses_one_ex_recovery_and_one_final_coupon(self):
        # Upstream normalization only: parity between supplied dirty and equivalent
        # clean + accrued. No assertion here validates actual issuer evidence.
        def bond(opening, terminal, paid):
            m = Market(start=100, step=100, rounds=2, shortBps=10000, fee=0, eventMax=30)
            m.place(0, 'L', True, 0, 1, 1000)
            m.place(0, 'S', False, 0, 1, 1030)
            for k, p in enumerate([opening, terminal], 1):
                m.mark(k*100,k,p)
                m.advance(k*100,k,'keeper')
            m.report(201,paid)
            m.resolve(202)
            for owner in ['L','S']:
                m.collect(203,owner)
            with self.assertRaises(ValueError):
                m.report(204,paid)
            self.assertEqual(m.next,0)
            return m.cash
        self.assertEqual(bond(985 + 15, 985, 30), bond(1000, 985, 30))
        self.assertEqual(bond(1000, 985, 30), {'L':1015, 'S':1015})
        self.assertEqual(bond(1000, 1000, 30), {'L':1030, 'S':1000})
        self.assertEqual(bond(1000, 400, 0), {'L':400, 'S':1630})
        self.assertEqual(bond(1000, 400, 15), {'L':415, 'S':1615})
