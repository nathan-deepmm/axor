"""Independent C1 released-cash conversion oracle (integer units, no market simulator).

The caller supplies only old, settled backing, net of market fees. Never pass
pending assets, prior funded claims, donations, or counterparty collateral.
Uncollected issued shares and outstanding exit shares are both in `supply`.
"""

from dataclasses import dataclass
from fractions import Fraction
from math import floor

MAX_PER_SIDE = 16
MAX_SUPPLY = (1 << 128) - 1
MAX_ENTRY = (1 << 96) - 1


@dataclass(frozen=True)
class Order:
    amount: int
    minimum: int = 0


@dataclass(frozen=True)
class Conversion:
    assets: int
    supply: int
    payouts: tuple[int | None, ...]  # None = return escrowed shares; zero is a real payout
    issues: tuple[int | None, ...]   # None = refund original assets
    exhausted: bool


def convert(assets: int, supply: int, *, exits=(), deposits=(), ended=False,
            held=False, pending_rights=False) -> Conversion:
    """Price one locked group, in recorded order, not one trade at a time.

    Once ended, deposits can independently be refunded while waiting for rights;
    this function only models a completed valuation. For subsequent terminal
    pulls call with one exit each, carrying forward the returned totals.
    """
    if held or pending_rights:
        raise ValueError("incomplete valuation")
    if assets < 0 or not 0 <= supply <= MAX_SUPPLY or (not supply and assets):
        raise ValueError("inconsistent balances")
    if max(len(exits), len(deposits)) > MAX_PER_SIDE:
        raise ValueError("queue full")
    if any(o.amount <= 0 or o.minimum < 0 for o in (*exits, *deposits)):
        raise ValueError("invalid order")
    if any(o.amount > MAX_ENTRY for o in deposits) or sum(o.amount for o in exits) > supply:
        raise ValueError("input exceeds bounds")

    price = Fraction(assets, supply) if supply else Fraction(1)
    exact = [o.amount * price for o in exits]
    payouts = [floor(x) if x >= o.minimum else None for x, o in zip(exact, exits)]
    retiring = sum(o.amount for o, out in zip(exits, payouts) if out is not None)
    closed = supply > 0 and retiring == supply
    if closed:
        # All exits necessarily qualified. Stable sort keeps earlier ties first.
        ranked = sorted(range(len(exits)), key=lambda i: exact[i] % 1, reverse=True)
        dust = assets - sum(floor(x) for x in exact)
        for i in ranked[:dust]:
            payouts[i] = floor(exact[i]) + 1

    remaining = assets - sum(n for n in payouts if n is not None)
    outstanding = supply - retiring
    exhausted = bool(supply and not assets)
    issues = []
    for order in deposits:
        shares = 0 if ended or exhausted or closed else floor(order.amount / price)
        if shares < max(1, order.minimum) or outstanding + shares > MAX_SUPPLY:
            issues.append(None)
        else:
            issues.append(shares)
            outstanding += shares
            remaining += order.amount
    return Conversion(remaining, outstanding, tuple(payouts), tuple(issues), exhausted)
