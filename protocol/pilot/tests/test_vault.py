import unittest

from vault_model import Conversion, MAX_ENTRY, MAX_PER_SIDE, MAX_SUPPLY, Order, convert


class VaultVectors(unittest.TestCase):
    def test_first_issue_is_independent_of_match_and_unsolicited_balance(self):
        # Only authorized receipts are inputs. A later fill changes exposure, not NAV.
        got = convert(0, 0, deposits=[Order(100), Order(25), Order(1, 2)])
        self.assertEqual(got, Conversion(125, 125, (), (100, 25, None), False))
        for matched in (0, 49, 100, 125):
            idle = got.assets - matched
            self.assertEqual(convert(idle + matched, got.supply, exits=[Order(25)]).payouts, (25,))

    def test_appendix_c_old_loss_paid_before_simultaneous_flows(self):
        got = convert(90, 100, exits=[Order(20, 18)], deposits=[Order(18, 20)])
        self.assertEqual(got, Conversion(90, 100, (18,), (20,), False))
        # A previous 18-unit funded payout is not part of the next valuation.
        self.assertEqual(convert(got.assets, got.supply, exits=[Order(20)]).payouts, (18,))

    def test_snapshot_not_sequential_repricing_and_minimums(self):
        # After rounding an exit, 4/2 would be the wrong price for the entrants.
        got = convert(5, 3, exits=[Order(1), Order(1, 2)],
                      deposits=[Order(1), Order(5), Order(5, 4), Order(5)])
        self.assertEqual(got, Conversion(14, 8, (1, None), (None, 3, None, 3), False))
        self.assertEqual(convert(5, 3, deposits=[Order(10)]).issues, (6,))
        self.assertEqual(convert(5, 3, deposits=[Order(2)] * 5).issues, (1,) * 5)

    def test_full_exit_largest_remainders_then_recorded_order(self):
        # Quotas 0.5, 1.5, 3.0. First tied remainder gets the last unit.
        got = convert(5, 10, exits=[Order(1), Order(3), Order(6)], deposits=[Order(16)])
        self.assertEqual(got, Conversion(0, 0, (1, 1, 3), (None,), False))
        self.assertEqual(convert(2, 5, exits=[Order(1), Order(2), Order(2)]).payouts, (0, 1, 1))
        self.assertEqual(convert(got.assets, got.supply, deposits=[Order(16)]).issues, (16,))

    def test_rejected_exit_keeps_residual_and_does_not_close(self):
        got = convert(2, 3, exits=[Order(1, 1), Order(2)], deposits=[Order(2)])
        self.assertEqual(got, Conversion(3, 4, (None, 1), (3,), False))

    def test_terminal_no_extra_mark_last_share_and_zero_backing(self):
        got = convert(7, 3, exits=[Order(1)], deposits=[Order(10)], ended=True)
        self.assertEqual(got, Conversion(5, 2, (2,), (None,), False))
        got = convert(got.assets, got.supply, exits=[Order(1)], ended=True)
        self.assertEqual(convert(got.assets, got.supply, exits=[Order(1)], ended=True).payouts, (3,))
        self.assertEqual(convert(0, 10, exits=[Order(6), Order(4, 1)], deposits=[Order(20)]),
                         Conversion(0, 4, (0, None), (None,), True))
        self.assertEqual(convert(0, 4, exits=[Order(4)], ended=True),
                         Conversion(0, 0, (0,), (), True))

    def test_incomplete_valuation_including_after_terminal(self):
        for hold in ({"held": True}, {"pending_rights": True}):
            for ended in (True, False):
                with self.assertRaises(ValueError):
                    convert(40, 50, exits=[Order(10)], ended=ended, **hold)

    def test_separate_capacity_and_extreme_ratios(self):
        n = MAX_PER_SIDE
        got = convert(n - 1, n, exits=[Order(1)] * n, deposits=[Order(1)] * n)
        self.assertEqual(got.payouts, (1,) * (n - 1) + (0,))
        self.assertEqual(got.issues, (None,) * n)
        # Very cheap shares: reject overflowing issuance, don't strand exits.
        got = convert(1, MAX_SUPPLY, exits=[Order(1)], deposits=[Order(MAX_ENTRY)])
        self.assertEqual(got, Conversion(1, MAX_SUPPLY - 1, (0,), (None,), False))
        for exits, deposits in (([Order(1)] * (n + 1), []), ([], [Order(1)] * (n + 1)),
                                ([], [Order(MAX_ENTRY + 1)]), ([Order(0)], []), ([Order(n + 1)], [])):
            with self.assertRaises(ValueError):
                convert(1, n, exits=exits, deposits=deposits)

    def test_integer_conservation_and_no_payout_from_entrants(self):
        for a in range(1, 14):
            for h in range(1, 14):
                for r in range(1, h + 1):
                    d = 7
                    got = convert(a, h, exits=[Order(r)], deposits=[Order(d)])
                    out = a * r // h
                    minted = d * h // a if r < h else 0
                    self.assertEqual(got.payouts, (out,))
                    self.assertEqual(got.issues, (minted or None,))
                    self.assertEqual(got.assets + out, a + (d if minted else 0))
                    self.assertEqual(got.supply + r, h + minted)
                    self.assertGreaterEqual(got.assets * h, a * got.supply)
