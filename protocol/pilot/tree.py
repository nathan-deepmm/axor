"""C1 reference auction: two volume-augmented AVLs and a search in lot rank.

Orders use the Solidity tuple layout. The caller supplies one funded order per
owner and unique, permanent FIFO ids. The trees are rebuilt for each auction.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple


class Order(NamedTuple):
    is_long: bool
    limit: int
    id: int
    amount: int


@dataclass(slots=True)
class _Node:
    order: Order
    index: int
    left: _Node | None = None
    right: _Node | None = None
    height: int = 1
    volume: int = field(init=False)

    def __post_init__(self):
        self.volume = self.order.amount

    @property
    def key(self) -> tuple[int, int]:
        o = self.order
        return (-o.limit if o.is_long else o.limit, o.id)

    def refresh(self) -> None:
        self.height = 1 + max(_height(self.left), _height(self.right))
        self.volume = _volume(self.left) + self.order.amount + _volume(self.right)


def _height(n: _Node | None) -> int:
    return n.height if n else 0


def _volume(n: _Node | None) -> int:
    return n.volume if n else 0


def _rotate_left(n: _Node) -> _Node:
    pivot = n.right
    assert pivot is not None
    n.right, pivot.left = pivot.left, n
    n.refresh()
    pivot.refresh()
    return pivot


def _rotate_right(n: _Node) -> _Node:
    pivot = n.left
    assert pivot is not None
    n.left, pivot.right = pivot.right, n
    n.refresh()
    pivot.refresh()
    return pivot


def _insert(n: _Node | None, leaf: _Node) -> _Node:
    if n is None:
        return leaf
    if leaf.key < n.key:
        n.left = _insert(n.left, leaf)
    else:
        n.right = _insert(n.right, leaf)
    n.refresh()
    balance = _height(n.left) - _height(n.right)
    if balance > 1:
        assert n.left is not None
        if leaf.key > n.left.key:
            n.left = _rotate_left(n.left)
        return _rotate_right(n)
    if balance < -1:
        assert n.right is not None
        if leaf.key < n.right.key:
            n.right = _rotate_right(n.right)
        return _rotate_left(n)
    return n


def _prefix(n: _Node | None, lots: int) -> Iterator[tuple[int, int]]:
    if not lots:
        return
    assert n is not None
    left = _volume(n.left)
    yield from _prefix(n.left, min(left, lots))
    if lots > left:
        take = min(n.order.amount, lots - left)
        yield n.index, take
        yield from _prefix(n.right, lots - left - take)


class AVL:
    """One side of the book. In-order traversal is best price, then FIFO."""

    def __init__(self):
        self.root: _Node | None = None

    @property
    def volume(self) -> int:
        return _volume(self.root)

    def insert(self, order: Order, index: int) -> None:
        if order.amount:
            self.root = _insert(self.root, _Node(order, index))

    def select(self, rank: int) -> Order:
        """Find the order containing the one-based lot rank in O(log n)."""
        if not 1 <= rank <= self.volume:
            raise IndexError(rank)
        n = self.root
        while n:
            left = _volume(n.left)
            if rank <= left:
                n = n.left
            elif rank <= left + n.order.amount:
                return n.order
            else:
                rank -= left + n.order.amount
                n = n.right
        raise AssertionError("inconsistent subtree volume")

    def prefix(self, lots: int) -> Iterator[tuple[int, int]]:
        """Yield input index and fill for the first lots, splitting the margin."""
        if not 0 <= lots <= self.volume:
            raise IndexError(lots)
        return _prefix(self.root, lots)


def clear(orders: Sequence[tuple[bool, int, int, int]]) -> tuple[list[int], int, int]:
    bids, asks = AVL(), AVL()
    for i, row in enumerate(orders):
        o = Order(*row)
        (bids if o.is_long else asks).insert(o, i)

    # With increasing rank, bids never rise and asks never fall. Search for
    # the last crossing lot, not the last crossing *order*. No per-lot loop.
    low, high = 0, min(bids.volume, asks.volume)
    while low < high:
        mid = (low + high + 1) // 2
        if bids.select(mid).limit >= asks.select(mid).limit:
            low = mid
        else:
            high = mid - 1
    fills = [0] * len(orders)
    for side in (bids, asks):
        for i, amount in side.prefix(low):
            fills[i] = amount
    return fills, asks.select(low).limit if low else 0, low
