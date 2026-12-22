"""Offline sensitivity screen, not a feed adapter or production calibration.

Read ONE series of normalized collateral-atom prices on a regular grid. No
coupon or currency conversion is inferred. Missing fixings must be explicit.
Each window starts with fresh collateral; this is not a rolling strategy P&L.
"""
import argparse
import csv
import json

from model import BPS, YEAR, U64, Market, require


def read_marks(f):
    rows = csv.DictReader(f)
    require(rows.fieldnames == ['second', 'price'], 'expected second,price')
    points = []
    for row in rows:
        t, p = row['second'], row['price']
        require(None not in row and t and t.isascii() and t.isdigit(), 'bad time')
        require(p == '' or p and p.isascii() and p.isdigit() and int(p) <= U64, 'bad price')
        points.append((int(t), None if p == '' else int(p)))
    require(len(points) >= 2, 'need at least two observations')
    step = points[1][0] - points[0][0]
    require(step > 0 and all(y[0] - x[0] == step for x, y in zip(points, points[1:])),
            'use an increasing regular grid; leave missing prices blank')
    return step, [p for _, p in points]


def screen(grid, prices, stride, bps, rate=0):
    """Every overlapping stride window; one newly funded lot on each side."""
    require(0 < stride < len(prices), 'stride outside available sample')
    step = grid * stride
    require(60 <= step <= YEAR and step % 4 == 0, 'unsupported interval')
    require(-BPS <= rate <= BPS and 0 < bps <= BPS, 'terms out of range')
    tested = missing = no_entry = clipped = worst = no_rematch = 0
    for p, end in zip(prices, prices[stride:]):
        if p is None or end is None:
            missing += 1
            continue
        if not p:
            no_entry += 1
            continue
        # A third mark leaves the book open so the second mark can attempt renewal.
        m = Market(start=step, step=step, rounds=3, shortBps=bps, fee=0, eventMax=0)
        m.place(0, 'long', True, rate, 1, p)
        m.place(0, 'short', False, rate, 1, m.terms.short_margin(p))
        for k, price in enumerate([p, end], 1):
            m.mark(k * step, k, price)
            m.advance(k * step, k, 'relay')
        loss = m.settlements[2].shortfall
        tested += 1
        clipped += int(loss > 0)
        worst = max(loss, worst)
        no_rematch += int(not m.matched)
    return dict(seconds=step, shortBps=bps, rateBps=rate, tested=tested, missing=missing,
                zeroOpen=no_entry, clipped=clipped, maxUnpaid=worst, noRematch=no_rematch)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=argparse.FileType('r'))
    parser.add_argument('--strides', type=int, nargs='+', default=[1])
    parser.add_argument('--buffers', type=int, nargs='+', default=[2500])
    parser.add_argument('--rate', type=int, default=0)
    args = parser.parse_args()
    grid, prices = read_marks(args.file)
    print(json.dumps([screen(grid, prices, s, b, args.rate)
                      for s in args.strides for b in args.buffers], indent=2))
