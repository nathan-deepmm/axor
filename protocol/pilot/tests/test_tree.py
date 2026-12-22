import random
import unittest

from tree import AVL, Order, clear


MAX_LOTS = (1 << 32) - 1
MAX_ID = (1 << 64) - 1


def sorted_oracle(orders):
    """Sort each side and walk the book one exhausted order at a time."""
    bids = sorted((i for i, o in enumerate(orders) if o.is_long and o.amount),
                  key=lambda i: (-orders[i].limit, orders[i].id))
    asks = sorted((i for i, o in enumerate(orders) if not o.is_long and o.amount),
                  key=lambda i: (orders[i].limit, orders[i].id))
    fills = [0] * len(orders)
    b = a = matched = rate = 0
    while b < len(bids) and a < len(asks):
        i, j = bids[b], asks[a]
        bid, ask = orders[i], orders[j]
        if bid.limit < ask.limit:
            break
        take = min(bid.amount - fills[i], ask.amount - fills[j])
        fills[i] += take
        fills[j] += take
        matched += take
        rate = ask.limit
        if fills[i] == bid.amount:
            b += 1
        if fills[j] == ask.amount:
            a += 1
    return fills, rate, matched


def random_books(count):
    rng = random.Random(0xC1)
    for case in range(count):
        n = rng.choice([32, 64, 128]) if case % 5 == 0 else rng.randrange(33)
        span = rng.choice([0, 1, 3, 10000])
        orders = [Order(bool(rng.getrandbits(1)), rng.randint(-span, span), MAX_ID - i,
                        rng.choice([0, 1, 2, 9, MAX_LOTS, rng.randint(1, MAX_LOTS)]))
                  for i in range(n)]
        rng.shuffle(orders)
        yield orders


class AVLTests(unittest.TestCase):
    def check_subtree(self, node, lower=None, upper=None):
        if node is None:
            return 0, 0
        if lower is not None:
            self.assertLess(lower, node.key)
        if upper is not None:
            self.assertLess(node.key, upper)
        lh, lv = self.check_subtree(node.left, lower, node.key)
        rh, rv = self.check_subtree(node.right, node.key, upper)
        self.assertLessEqual(abs(lh - rh), 1)
        self.assertEqual(node.height, 1 + max(lh, rh))
        self.assertEqual(node.volume, lv + node.order.amount + rv)
        return node.height, node.volume

    def test_all_rotations_and_subtree_totals_after_each_insert(self):
        for ids in ([3, 2, 1], [1, 2, 3], [3, 1, 2], [1, 3, 2]):
            tree = AVL()
            for i, oid in enumerate(ids):
                tree.insert(Order(True, 7, oid, oid * 5), i)
                self.check_subtree(tree.root)
            assert tree.root is not None
            self.assertEqual(tree.root.order.id, 2)
        rng = random.Random(175)
        for side in (True, False):
            for prices in (range(128), reversed(range(128)), rng.choices(range(-8, 8), k=128)):
                tree = AVL()
                total = 0
                for i, price in enumerate(prices):
                    amount = rng.choice([0, 1, 3, MAX_LOTS])
                    tree.insert(Order(side, price, MAX_ID - i, amount), i)
                    total += amount
                    self.check_subtree(tree.root)
                    self.assertEqual(tree.volume, total)

    def test_every_lot_boundary_and_partial_prefix(self):
        for side in (True, False):
            tree = AVL()
            orders = [Order(side, price, oid, qty) for price, oid, qty in
                      [(0, 8, 3), (1, 4, 5), (0, 2, 2), (-1, 1, 4), (2, 5, 0)]]
            for i, order in enumerate(orders):
                tree.insert(order, i)
            priority = [1, 2, 0, 3] if side else [3, 2, 0, 1]
            expanded = [i for i in priority for _ in range(orders[i].amount)]
            self.assertEqual(list(tree.prefix(0)), [])
            for rank, i in enumerate(expanded, 1):
                self.assertEqual(tree.select(rank), orders[i])
                expected = [(j, expanded[:rank].count(j)) for j in priority if j in expanded[:rank]]
                self.assertEqual(list(tree.prefix(rank)), expected)
            for invalid in (0, tree.volume + 1):
                with self.assertRaises(IndexError):
                    tree.select(invalid)


class AuctionTests(unittest.TestCase):
    def test_empty_zero_and_uncrossed(self):
        self.assertEqual(clear([]), ([], 0, 0))
        self.assertEqual(clear([(True, 5, 1, 2)]), ([0], 0, 0))
        self.assertEqual(clear([(False, -3, 2, 5), (True, -4, 1, 8), (True, 4, 3, 0)]),
                         ([0, 0, 0], 0, 0))

    def test_signed_rate_price_before_fifo_and_partial_ask(self):
        orders = [(False, -5, 9, 8), (True, -5, 7, 3), (False, -5, 3, 2),
                  (True, -3, 30, 4), (False, -6, 55, 1), (True, -6, 25, 20),
                  (False, -4, 56, 99)]
        self.assertEqual(clear(orders), ([4, 3, 2, 4, 1, 0, 0], -5, 7))

    def test_zero_rate_and_partial_bid(self):
        orders = [(True, 0, MAX_ID, 4), (False, 0, 2, 3), (True, 0, 1, 2)]
        self.assertEqual(clear(orders), ([1, 3, 2], 0, 3))

    def test_large_book_full_width(self):
        for n in (32, 64, 128):
            orders = [(i % 2 == 0, 10000 if i % 2 == 0 else -10000, MAX_ID - i, MAX_LOTS)
                      for i in range(n)]
            self.assertEqual(clear(orders), ([MAX_LOTS] * n, -10000, n // 2 * MAX_LOTS))

    def test_seeded_differential(self):
        for case, orders in enumerate(random_books(1500)):
            with self.subTest(case=case, n=len(orders)):
                actual = clear(orders)
                self.assertEqual(actual, sorted_oracle(orders))
                fills, rate, matched = actual
                for side in (True, False):
                    self.assertEqual(sum(f for f, o in zip(fills, orders) if o.is_long == side), matched)
                for f, o in zip(fills, orders):
                    self.assertTrue(0 <= f <= o.amount)
                    if f:
                        self.assertTrue(o.limit >= rate if o.is_long else o.limit <= rate)
