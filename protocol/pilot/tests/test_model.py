"""Independent integer examples, boundary tests and seeded C1 ledger properties."""

import json
import random
import subprocess
import sys
import unittest
from collections import Counter
from copy import deepcopy
from dataclasses import FrozenInstanceError
from fractions import Fraction
from math import ceil
from pathlib import Path

from model import Market, Settlement
from replay import replay


BASE = dict(start=10_000, step=400, rounds=3, fee=0, shortBps=2500, eventMax=0)
YEAR = 31_536_000
MAX32, MAX64, MAX96 = (2**n - 1 for n in (32, 64, 96))


def market(**overrides):
    return Market(**(BASE | overrides))


def pair(m, lots=1, long=500, short=500, rate=0):
    m.place(0, "L", True, 10_000, lots, long)
    m.place(0, "S", False, rate, lots, short)


def tick(m, price, caller="relay"):
    k = m.next
    t = m.terms.time(k)
    m.mark(t, k, price)
    m.advance(t, k, caller)


class LedgerCase(unittest.TestCase):
    def reject(self, m, method, *args, **kwargs):
        # Include clock, fixture records, FIFO ids and flags absent from snapshots.
        before = deepcopy(vars(m))
        with self.assertRaises(ValueError, msg=(method, args, kwargs)):
            getattr(m, method)(*args, **kwargs)
        self.assertEqual(vars(m), before)


class InputsAndClock(LedgerCase):
    def test_descriptor_boundaries(self):
        for key, bad in {
            "rounds": [1, 10_001, 2.0], "step": [56, 61, YEAR + 4],
            "start": [-1, 99, MAX64 - 1599], "shortBps": [0, 10_001, True],
            "fee": [-1, MAX64 + 1, False, "3"], "eventMax": [-1, MAX64 + 1, None],
        }.items():
            for value in bad:
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    market(**{key: value})
        m = market(rounds=10_000, step=60, shortBps=1, fee=MAX64, eventMax=MAX64)
        self.assertEqual(m.sponsor, MAX64 * 10_000)
        self.assertEqual(m.terms.time(10_000), 10_000 + 9999 * 60)
        with self.assertRaises(FrozenInstanceError):
            setattr(m.terms, "fee", 0)
        last = market(start=MAX64 - 1600)
        last.advance(MAX64, 1, "relay")
        self.assertEqual(last.next, 0)

    def test_order_bounds_and_exact_types(self):
        m = market(fee=7)
        place = [0, "trader", True, 0, 1, 15]
        for index, bad in enumerate([
            [-1, False, 1.0, MAX64 + 1], [None, "", " ", 123], [0, 1, "long"],
            [-10_001, 10_001, 0.0, False], [0, MAX32 + 1, True], [14, MAX96 + 1, 15.0],
        ]):
            for value in bad:
                args = place.copy()
                args[index] = value
                self.reject(m, "place", *args)
        m.place(*place)
        self.assertEqual(m.seats["trader"].id, 1)
        self.reject(m, "place", 0, "trader", False, -10_000, 1, 20)
        self.reject(m, "stop", 0, "nobody")
        self.reject(m, "withdraw", 0, "trader")

    def test_book_limit_reuse_and_id_exhaustion(self):
        m = market()
        for i in range(32):
            m.place(1, str(i), i < 16, 0, 1, 100)
        self.reject(m, "place", 1, "32", False, 0, 1, 100)
        m.stop(2, "31")
        m.place(2, "32", False, 0, 1, 100)
        self.assertEqual(m.seats["32"].id, 33)
        tick(m, 100)
        self.assertEqual(m.matched, 16)
        for owner in m.seats:
            m.stop(10_001, owner)
        tick(m, 100)
        self.assertEqual(m.cash, {str(i): 100 for i in range(33)})
        self.assertFalse(m.seats)
        # Synthesize the distant boundaries rather than looping over 2**64 orders.
        m = market()
        m._last_id = MAX64 - 1
        m.place(0, "last", True, 0, 1, 100)
        self.reject(m, "place", 1, "wrap", True, 0, 1, 100)
        m = market()
        m.place(0, "winner", True, 0, 1, MAX96)
        m.seats["winner"].budget = 2**112 - 2
        m.place(0, "fits", True, 0, 1, 1)
        self.reject(m, "place", 0, "overflow", True, 0, 1, 1)

    def test_lock_inclusive_delayed_relay_and_final_round(self):
        m = market(rounds=2)
        self.assertEqual(m.lock_time, 9900)
        m.place(9899, "L", True, 0, 1, 100)
        m.place(9899, "S", False, 0, 1, 100)
        self.reject(m, "stop", 9900, "L")
        self.reject(m, "place", 9900, "new", True, 0, 1, 100)
        m.mark(10_099, 1, 100)
        self.reject(m, "stop", 10_100, "S")
        m.advance(10_200, 1, "first")
        self.assertEqual((m.next, m.matched, m.price), (2, 1, 100))
        self.reject(m, "place", 10_201, "new", True, 0, 1, 100)
        m.stop(10_299, "L")
        self.reject(m, "stop", 10_299, "L")
        self.reject(m, "stop", 10_300, "S")
        tick(m, 103)
        self.assertEqual(m.cash, {"L": 103, "S": 97})
        self.assertEqual(m.lock_time, 0)
        self.reject(m, "advance", 10_500, 0, "again")
        self.reject(m, "place", 10_500, "L", True, 0, 1, 100)

    def test_archive_is_local_final_exact_and_causal(self):
        m = market(fee=7)
        other = market(fee=7)
        self.reject(m, "advance", 9999, 1, "early")
        for k in [0, True, 1.0, 2, 4]:
            self.reject(m, "mark", 10_000, k, 50)
            self.reject(m, "advance", 10_000, k, "relay")
        for price in [-1, True, 1.5, MAX64 + 1]:
            self.reject(m, "mark", 10_000, 1, price)
        for t in [9999, 10_100]:
            self.reject(m, "mark", t, 1, 50)
            self.reject(m, "mark", 10_000, 1, 50, observed=t)
        m.mark(10_099, 1, 51, observed=10_000)
        mark = m.marks[1]
        self.assertEqual((mark.observed, mark.published), (10_000, 10_099))
        with self.assertRaises(FrozenInstanceError):
            setattr(mark, "price", 52)
        with self.assertRaises(TypeError):
            m.marks[1] = mark  # type: ignore[index]  # deliberate mutation attempt
        self.reject(m, "mark", 10_099, 1, 52)
        self.reject(m, "advance", 10_098, 1, "backwards")
        self.reject(other, "advance", 10_199, 1, "relay")
        other.advance(10_200, 1, "relay")
        self.assertEqual((other.next, other.price, other.cash), (0, 0, {"sponsor": 21}))
        m.advance(11_000, 1, "first")  # archived mark wins, never a newer quote
        self.assertEqual((m.next, m.price, m.cash), (2, 51, {"first": 7}))
        self.reject(m, "advance", 11_000, 1, "second")
        self.reject(m, "mark", 11_000, 2, 99)
        self.reject(m, "mark", 11_000, 3, 99)
        m.advance(11_000, 2, "second")
        self.assertEqual((m.price, m.cash), (51, {"first": 7, "sponsor": 14}))


class AuctionAndSettlement(LedgerCase):
    def test_price_priority_fifo_partial_equality_and_uniform_rate(self):
        m = market(start=YEAR, step=YEAR, rounds=2)
        for name, side, limit, q in [
            ("first", True, 300, 3), ("later", True, 300, 1), ("best", True, 500, 2),
            ("expensive", False, 301, 1), ("marginal", False, 300, 3), ("cheap", False, -40, 1),
        ]:
            m.place(0, name, side, limit, q, 1000)
        tick(m, 100)
        self.assertEqual((m.rate, m.matched), (300, 4))
        self.assertEqual({n: s.lots for n, s in m.seats.items()},
                         {"first": 2, "later": 0, "best": 2, "expensive": 0, "marginal": 3, "cheap": 1})
        tick(m, 100)
        self.assertEqual(m.cash, {"first": 994, "later": 1000, "best": 994,
                                  "expensive": 1000, "marginal": 1009, "cheap": 1003})

    def test_fifo_survives_roll_cancel_reenter_loses_priority(self):
        m = market(rounds=4)
        pair(m, rate=-100)
        m.place(0, "cancel", False, -100, 1, 100)
        m.place(0, "next", False, -100, 1, 100)
        tick(m, 100)
        m.stop(10_001, "cancel")
        self.assertEqual(m.cash["cancel"], 100)
        m.place(10_001, "cancel", False, -100, 1, 100)
        tick(m, 100)
        self.assertEqual((m.seats["S"].id, m.seats["S"].lots, m.rate), (2, 1, -100))
        m.stop(10_401, "S")
        self.reject(m, "place", 10_401, "S", True, 0, 1, 100)
        tick(m, 100)
        self.assertEqual((m.seats["next"].lots, m.seats["cancel"].lots), (1, 0))
        self.assertEqual(m.withdraw(10_801, "cancel"), 100)
        self.assertEqual(m.seats["cancel"].budget, 100)

    def test_per_lot_signed_truncation_and_net_before_cap(self):
        # (open, annual bps, close, q, funding, raw, paid, total shortfall)
        for p, rate, end, q, f, raw, paid, loss in [
            (105, -150, 106, 3, -1, 2, 2, 0), (105, 150, 106, 3, 1, 0, 0, 0),
            (100, 10_000, 0, 1, 100, -200, -100, 100),
            (100, -10_000, 40, 1, -100, 40, 25, 15),
            (100, 2000, 140, 1, 20, 20, 20, 0),
            (101, 0, 160, 2, 0, 59, 26, 66), (100, 0, 125, 1, 0, 25, 25, 0),
        ]:
            with self.subTest(rate=rate, end=end):
                m = market(start=YEAR, step=YEAR, rounds=2)
                pair(m, q, rate=rate)
                tick(m, p)
                tick(m, end)
                record = m.settlements[2]
                self.assertEqual((m.funding, record.raw, record.paid, record.shortfall), (f, raw, paid, loss))
                self.assertEqual(m.cash, {"L": 500 + q * paid, "S": 500 - q * paid})
                self.assertEqual((m.price, m.rate, m.matched, m.next), (end, 0, 0, 0))

    def test_ten_days_funding_then_idle_no_accrual(self):
        for rate, delta in [(365, 190), (-365, 210)]:
            m = market(start=864_000, step=864_000, rounds=4)
            pair(m, 10, 10_000, 10_000, rate)
            tick(m, 1000)
            m.stop(864_001, "S")
            m.mark(1_728_001, 2, 1020)
            m.advance(2_200_000, 2, "late")
            self.assertEqual((m.rate, m.matched), (0, 0))
            self.assertEqual(m.seats["L"].budget, 10_000 + delta)
            tick(m, 555)
            tick(m, 800)
            self.assertEqual(m.funding, 1 if rate > 0 else -1)
            self.assertEqual(m.cash, {"L": 10_000 + delta, "S": 10_000 - delta})

    def test_cumulative_funding_uses_previous_rate_and_quantity(self):
        m = market(start=YEAR, step=YEAR, rounds=4)
        pair(m, lots=2, long=3000, short=1000, rate=365)
        tick(m, 1000)
        m.stop(YEAR + 1, "S")
        m.place(YEAR + 1, "incoming", False, -365, 1, 1000)
        tick(m, 990)
        self.assertEqual((m.funding, m.matched, m.rate), (36, 1, -365))
        self.assertEqual(m.cash, {"S": 1092})
        self.assertEqual(m.seats["incoming"].budget, 1000)
        tick(m, 1010)
        self.assertEqual(m.funding, 0)
        tick(m, 1000)
        self.assertEqual(m.funding, -36)
        self.assertEqual(m.cash, {"S": 1092, "L": 2990, "incoming": 918})

    def test_gap_then_reversal_no_iou_and_no_unfunded_renewal(self):
        m = market()
        pair(m, long=100, short=25)
        tick(m, 100)
        tick(m, 140)
        self.assertEqual(m.settlements[2].shortfall, 15)
        self.assertEqual((m.cash, m.seats, m.matched), ({"L": 125}, {}, 0))
        tick(m, 100)
        self.assertEqual(m.cash, {"L": 125})

    def test_maximum_quantities_and_winning_balance_wider_than_deposit(self):
        m = market(rounds=2, shortBps=10_000)
        for owner in ["L1", "S1", "L2", "S2"]:
            m.place(0, owner, owner.startswith("L"), 0, MAX32, MAX96)
        tick(m, MAX64)
        self.assertEqual(m.matched, 8_589_934_590)
        tick(m, 0)
        for i in ["1", "2"]:
            self.assertEqual(m.cash["L" + i], MAX96 - MAX32 * MAX64)
            self.assertEqual(m.cash["S" + i], MAX96 + MAX32 * MAX64)

    def test_fee_weights_rounding_idle_and_final_stop(self):
        m = market(fee=13)
        pair(m, lots=2)
        m.place(0, "idle", True, -1, 1, 500)
        tick(m, 100)
        self.assertEqual(m.settlements[1], Settlement(0, 0, 0, 0, 3, 4, 1))
        tick(m, 100)
        self.assertEqual(m.settlements[2], Settlement(2, 0, 0, 0, 7, 1, 6))
        self.assertEqual(m.snapshot()["seats"], {"L": [493, 2], "S": [493, 2], "idle": [495, 0]})
        m.stop(10_401, "L")
        tick(m, 100)
        self.assertEqual(m.settlements[3], Settlement(2, 0, 0, 0, 5, 2, 3))
        self.assertEqual(m.cash, {"L": 487, "S": 489, "idle": 495, "relay": 39, "sponsor": 29})

    def test_empty_book_subsidy_and_unit_fee_zero(self):
        m = market(fee=1)
        tick(m, 100)
        self.assertEqual((m.sponsor, m.cash), (2, {"relay": 1}))
        m.place(10_001, "a", True, 4, 1, 200)
        m.place(10_001, "b", False, 5, 1, 200)
        tick(m, 100)
        self.assertEqual((m.matched, m.rate, m.sponsor), (0, 0, 1))
        tick(m, 100)
        self.assertEqual(m.cash, {"relay": 3, "a": 200, "b": 200})

    def test_fee_cushion_is_reserved_after_debit(self):
        for amount, expected in [(27, 14), (39, 26), (40, 27)]:
            m = market(fee=13)
            m.place(0, "a", True, 0, 1, amount)
            tick(m, 1)
            if amount == 40:
                self.assertEqual(m.seats["a"].budget, expected)
                tick(m, 1)
                self.assertEqual(m.cash["a"], 14)
            else:
                self.assertNotIn("a", m.seats)
                self.assertEqual(m.cash["a"], expected)

    def test_zero_before_maturity_counts_jobs_but_no_event(self):
        m = market(fee=7, eventMax=5)
        pair(m, long=300, short=300)
        tick(m, 100)
        m.place(10_001, "idle", True, 0, 1, 300)
        tick(m, 0)
        self.assertEqual(m.settlements[2].weight, 5)
        self.assertEqual(m.cash, {"L": 195, "S": 395, "idle": 299, "relay": 14, "sponsor": 18})
        self.assertEqual((m.next, m.escrow, m.rights), (0, 0, {}))
        self.reject(m, "resolve", 11_600)
        m = market(fee=7)
        pair(m)
        tick(m, 0)
        self.assertEqual((m.next, m.cash), (0, {"L": 497, "S": 497, "sponsor": 20, "relay": 7}))


class EventAndCash(LedgerCase):
    def test_full_book_simultaneous_exits_detach_and_collect_in_reverse(self):
        m = market(rounds=2, eventMax=5, fee=65)
        names = [str(i) for i in range(32)]
        for i, name in enumerate(names):
            m.place(0, name, i < 16, 0, 1, 500)
        tick(m, 100)
        for name in names:
            m.stop(10_001, name)
        tick(m, 100)
        self.assertEqual((m.settlements[2].weight, m.escrow, len(m.rights)), (64, 80, 32))
        self.assertEqual((m.cash["sponsor"], m.cash["relay"]), (128, 130))
        m.report(10_401, 2)
        m.resolve(10_402)
        # Each pays 2 on entry, then 1 for the lot and 1 for the stop.
        for name in reversed(names):
            m.collect(10_402, name)
            self.assertEqual(m.withdraw(10_402, name), 498 if int(name) < 16 else 494)
        self.assertEqual((m.seats, m.rights, m.escrow), ({}, {}, 0))

    def test_reserve_only_penultimate_ceil_then_cap_excludes_escrow(self):
        m = market(eventMax=5)
        pair(m, lots=3, long=303, short=78)
        tick(m, 101)
        self.assertEqual(m.matched, 3)  # 3 * ceil(25.25)
        tick(m, 101)
        self.assertEqual(m.matched, 2)  # only 2 * (26 + 5) now fit
        m.stop(10_401, "S")
        tick(m, 160)
        self.assertEqual(m.cash, {"L": 355, "S": 16})
        self.assertEqual(m.settlements[3].shortfall, 66)
        self.assertEqual((m.rights, m.escrow), ({"L": (2, 0), "S": (0, 2)}, 10))
        self.assertEqual(m.withdraw(10_801, "L"), 355)
        self.reject(m, "withdraw", 10_802, "L")
        self.reject(m, "collect", 10_802, "S")
        m.report(11_599, 2, proof="verified-partial")
        before = m.snapshot()
        m.resolve(12_000)  # proof still wins after deadline
        self.assertEqual(m.snapshot(), before)
        self.assertEqual(m.event_paid, 2)
        self.reject(m, "resolve", 12_000)
        self.reject(m, "collect", 12_000, "stranger")
        self.assertEqual(m.collect(12_000, "S"), 6)
        self.assertEqual((m.cash, m.escrow), ({"S": 22}, 4))
        self.assertEqual(m.collect(12_000, "L"), 4)
        self.reject(m, "collect", 12_000, "L")
        m.withdraw(12_000, "L")
        self.assertEqual((m.withdrawn, m.rights, m.escrow), ({"L": 359}, {}, 0))

    def test_report_window_before_relay_zero_or_full_payout(self):
        for paid in [0, 5]:
            m = market(rounds=2, eventMax=5)
            pair(m)
            tick(m, 100)
            self.reject(m, "report", 10_399, paid)
            for amount in [-1, 6, False, 1.0]:
                self.reject(m, "report", 10_400, amount)
            self.reject(m, "report", 10_400, paid, proof="")
            m.report(10_400, paid)
            with self.assertRaises(FrozenInstanceError):
                setattr(m.report_fixture, "paid", 1)
            self.reject(m, "report", 10_400, 3)
            self.reject(m, "resolve", 10_400)
            tick(m, 0)  # a valid zero at maturity does detach
            m.resolve(10_400)
            self.reject(m, "report", 10_401, 1)
            self.assertEqual(m.collect(10_401, "L"), paid)
            self.assertEqual(m.collect(10_401, "S"), 5 - paid)
            self.assertEqual(m.cash, {"L": 400 + paid, "S": 600 - paid})
            self.assertFalse(m.rights)
            self.assertEqual(m.escrow, 0)

    def test_maturity_price_timeout_independent_event_longstop(self):
        m = market(rounds=2, fee=7, eventMax=5)
        pair(m, 3, 500, 200, rate=400)
        tick(m, 100)
        self.reject(m, "advance", 10_599, 2, "second")
        m.withdraw(10_599, "relay")  # cash is final during an outage
        m.advance(10_600, 2, "second")
        self.assertEqual(m.cash, {"L": 497, "S": 182, "sponsor": 13})
        self.assertEqual((m.price, m.rate, m.matched, m.next), (100, 0, 0, 0))
        self.assertNotIn(2, m.settlements)
        self.assertEqual(m.escrow, 15)
        self.reject(m, "resolve", 11_199)
        self.reject(m, "report", 11_200, 5)
        m.resolve(11_200)
        self.assertEqual((m.event_paid, m.escrow), (2, 15))
        self.reject(m, "report", 11_201, 0)
        self.assertEqual(m.collect(11_201, "L"), 6)
        self.assertEqual(m.collect(11_201, "S"), 9)
        self.assertEqual(m.cash, {"L": 503, "S": 191, "sponsor": 13})

    def test_earlier_timeout_releases_positions_without_funding_or_fee(self):
        m = market(start=YEAR, step=YEAR, fee=7, eventMax=5)
        pair(m, rate=10_000)
        tick(m, 100)
        m.advance(3 * YEAR, 2, "late")
        self.assertEqual((m.price, m.funding, m.escrow), (100, 0, 0))
        self.assertEqual(m.cash, {"L": 497, "S": 497, "relay": 7, "sponsor": 20})
        self.reject(m, "advance", 3 * YEAR, 3, "late")
        self.reject(m, "resolve", 5 * YEAR)


class SeededProperties(unittest.TestCase):
    def test_chunked_matching_vs_expanded_unit_lists(self):
        rng = random.Random(0xC101)
        for trial in range(300):
            m = market()
            bids, asks = [], []
            for i in range(rng.randint(1, 32)):
                side = rng.choice([True, False])
                rate = rng.randint(-4, 4)
                cap, amount = rng.randint(1, 9), rng.randint(1, 12)
                m.place(0, str(i), side, rate, cap, amount)
                book = bids if side else asks
                book.extend([(rate, str(i))] * min(amount, cap))
            bids.sort(key=lambda x: -x[0])
            asks.sort(key=lambda x: x[0])
            fills = Counter()
            accepted = []
            for (bid, long), (ask, short) in zip(bids, asks):
                if bid >= ask:
                    fills.update([long, short])
                    accepted.append(ask)
            tick(m, 1)
            self.assertEqual((m.rate, m.matched), (max(accepted, default=0), len(accepted)), trial)
            self.assertEqual({n: s.lots for n, s in m.seats.items()}, {n: fills[n] for n in m.seats}, trial)

    def check_owners(self, m, expected, deposited):
        # Before resolution, attribute the pot to its funding shorts at cost.
        # Once final, include exactly the liabilities still awaiting collection.
        actual = Counter(m.cash) + Counter(m.withdrawn)
        actual["sponsor"] += m.sponsor
        actual.update({n: s.budget for n, s in m.seats.items()})
        paid = m.event_paid or 0
        claims = {n: longs * paid + shorts * (m.terms.eventMax - paid)
                  for n, (longs, shorts) in m.rights.items()}
        self.assertEqual(sum(claims.values()), m.escrow)
        actual.update(claims)
        self.assertEqual(actual, expected)
        self.assertEqual(sum(actual.values()), deposited)
        self.assertTrue(all(x >= 0 for x in actual.values()))
        self.assertTrue(all(x > 0 for x in m.cash.values()))
        for side in [True, False]:
            self.assertEqual(sum(s.lots for s in m.seats.values() if s.is_long == side), m.matched)
        for s in m.seats.values():
            cost = m.price if s.is_long else ceil(Fraction(m.price * m.terms.shortBps, 10_000))
            if not s.is_long and m.next == m.terms.rounds:
                cost += m.terms.eventMax
            self.assertLessEqual(s.lots, s.max_lots)
            self.assertGreaterEqual(s.budget, 2 * m.terms.fee + cost * s.lots)

    def test_owner_conservation_through_random_multi_round_histories(self):
        rng = random.Random(0xC102)
        names = ["sponsor", "relay"] + [f"trader{i}" for i in range(8)]
        for case in range(100):
            with self.subTest(case=case):
                fee, rounds = rng.randrange(50), rng.randint(2, 8)
                m = market(start=YEAR, step=YEAR, fee=fee, rounds=rounds,
                           shortBps=rng.randint(1, 10_000), eventMax=rng.randrange(50))
                deposited = fee * rounds
                expected = Counter(sponsor=deposited)
                total_funding = 0
                while m.next:
                    k = m.next
                    t = k * YEAR
                    for name in names:
                        if name in m.seats and rng.randrange(6) == 0:
                            m.stop(t - YEAR // 2, name)
                        if name not in m.seats and k < rounds and rng.randrange(3):
                            amount = rng.randint(2 * fee + 1, 2000)
                            m.place(t - YEAR // 2, name, rng.choice([True, False]),
                                    rng.randint(-10_000, 10_000), rng.randint(1, 10), amount)
                            expected[name] += amount
                            deposited += amount
                        self.check_owners(m, expected, deposited)
                    caller = rng.choice(names)
                    if rng.randrange(9) == 0:
                        m.advance(t + YEAR // 2, k, caller)
                    else:
                        price = rng.randint(1, 600) if rng.randrange(16) else 0
                        m.mark(t, k, price)
                        # Independently use exact fractions and old quantities, not the audit record.
                        f = int(Fraction(m.price * m.rate, 10_000))
                        total_funding += f
                        cap = ceil(Fraction(m.price * m.terms.shortBps, 10_000))
                        net = sorted([-m.price, price - m.price - f, cap])[1]
                        jobs = sum(s.stopping for s in m.seats.values()) if k == rounds else len(m.seats)
                        w = 2 * m.matched + jobs
                        unit = fee // w if w else 0
                        for name, s in m.seats.items():
                            expected[name] += net * s.lots * (1 if s.is_long else -1)
                            expected[name] -= unit * (s.lots + int(k != rounds or s.stopping))
                        expected[caller] += fee
                        expected["sponsor"] -= fee - w * unit
                        m.advance(t, k, caller)
                    self.assertEqual(m.funding, total_funding)
                    self.check_owners(m, expected, deposited)
                    if m.cash:
                        m.withdraw(m.now, rng.choice(list(m.cash)))
                        self.check_owners(m, expected, deposited)
                if m.rights:
                    if rng.randrange(2):
                        paid = rng.randint(0, m.terms.eventMax)
                        m.report(m.now, paid)
                    else:
                        paid = m.terms.eventMax // 2
                    m.resolve((rounds + 2) * YEAR)
                    for name, (long, short) in m.rights.items():
                        expected[name] += paid * (long - short)
                    self.check_owners(m, expected, deposited)
                    owners = list(m.rights)
                    rng.shuffle(owners)
                    for owner in owners:
                        m.collect(m.now, owner)
                        self.check_owners(m, expected, deposited)
                for owner in list(m.cash):
                    m.withdraw(m.now, owner)
                self.assertEqual(Counter(m.withdrawn), expected)


class ReplayTests(unittest.TestCase):
    @staticmethod
    def cli(text):
        path = Path(__file__).resolve().parents[1] / "replay.py"
        return subprocess.run([sys.executable, "-B", str(path)], input=text, text=True,
                              capture_output=True, check=False, timeout=10)

    def test_exact_golden_trace_cli_and_independent_snapshots(self):
        trace = {"config": BASE | {"rounds": 2, "fee": 7, "eventMax": 5}, "actions": [
            ["place", 100, "alice", True, 500, 3, 500], ["place", 100, "bob", False, 0, 3, 200],
            ["mark", 10_000, 1, 100], ["advance", 10_001, 1, "relay"],
            ["mark", 10_400, 2, 98], ["advance", 10_400, 2, "relay"],
            ["report", 10_400, 2], ["resolve", 10_401], ["collect", 10_402, "alice"],
            ["withdraw", 10_403, "alice"],
        ]}
        first = dict(next=1, price=0, rate=0, matched=0, funding=0, sponsor=14, escrow=0,
                     cash={}, seats={"alice": [500, 0]}, rights={}, withdrawn={})
        both = first | {"seats": {"alice": [500, 0], "bob": [200, 0]}}
        open_book = both | dict(next=2, price=100, matched=3, sponsor=13, cash={"relay": 7},
                                seats={"alice": [497, 3], "bob": [197, 3]})
        closed = first | dict(next=0, price=98, sponsor=0, escrow=15, seats={},
                              rights={"alice": [3, 0], "bob": [0, 3]},
                              cash={"alice": 488, "bob": 185, "relay": 14, "sponsor": 12})
        collected = closed | dict(escrow=9, rights={"bob": [0, 3]},
                                  cash={"alice": 494, "bob": 185, "relay": 14, "sponsor": 12})
        end = collected | dict(cash={"bob": 185, "relay": 14, "sponsor": 12}, withdrawn={"alice": 494})
        expected = [first, both, both, open_book, open_book, closed, closed, closed, collected, end]
        output = self.cli(json.dumps(trace))
        self.assertEqual((output.returncode, output.stderr), (0, ""))
        self.assertEqual(json.loads(output.stdout), expected)
        actual = replay(trace)
        self.assertEqual(actual, expected)
        actual[1]["seats"]["alice"][0] = 0
        actual[5]["rights"].clear()
        actual[5]["cash"].clear()
        self.assertEqual(actual[2], both)
        self.assertEqual(actual[6], closed)

    def test_cli_lossless_integer_stop_and_withdraw(self):
        trace = {"config": BASE, "actions": [["place", 1, "a", False, -10_000, MAX32, MAX96],
                                             ["stop", 2, "a"], ["withdraw", 2, "a"]]}
        out = self.cli(json.dumps(trace))
        self.assertEqual(out.returncode, 0, out.stderr)
        result = json.loads(out.stdout, parse_float=lambda s: self.fail(s))
        self.assertEqual(result[0]["seats"], {"a": [MAX96, 0]})
        self.assertEqual(result[1]["cash"], {"a": MAX96})
        self.assertEqual(result[2]["withdrawn"], {"a": MAX96})

    def test_cli_rejects_malformed_and_invalid_traces_without_partial_stdout(self):
        valid = json.dumps({"config": BASE, "actions": []})
        self.assertEqual(replay(json.loads(valid)), [])
        for text in [valid + valid, valid.replace('"fee": 0', '"fee": 0, "fee": 1'),
                     valid.replace('"fee": 0', '"fee": 0.0'), valid.replace('"fee": 0', '"fee": NaN'),
                     json.dumps({"config": BASE, "actions": [["mark", 10_000, 1, 5], ["mark", 10_000, 1, 6]]})]:
            out = self.cli(text)
            self.assertNotEqual(out.returncode, 0)
            self.assertEqual(out.stdout, "")
            self.assertIn("replay:", out.stderr)
            self.assertNotIn("Traceback", out.stderr)

    def test_trace_schema_and_action_allowlist(self):
        for trace in [None, [], {}, {"config": BASE, "actions": [], "x": 1},
                      {"config": {}, "actions": []}, {"config": BASE | {"x": 1}, "actions": []},
                      {"config": BASE, "actions": {}}, {"config": [], "actions": []}]:
            with self.assertRaises(ValueError):
                replay(trace)
        for bad in [None, [], "mark", [0], ["snapshot"], ["_credit", "x", 5],
                    ["mark", 10_000, 1], ["advance", 10_000, 1, "a", 4], ["resolve", True]]:
            with self.assertRaisesRegex(ValueError, r"actions\[0\]"):
                replay({"config": BASE, "actions": [bad]})
