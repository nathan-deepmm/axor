"""Read the checked-in reader and verify it against a trusted C1 checkout."""
import argparse
from importlib import import_module
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

HERE = Path(__file__).resolve().parent
PIN = '501db0698388cd355fa1f54bd5bb4bd0204667c6'
SECTIONS = ('ownership clock matching fees payment vault swap algorithms cost '
            'scale tracking reproduce').split()
COSTS = ('stopAll closeMark closeAndDetach report resolve collectAndWithdrawAll '
         'sponsorPull relayPull').split()


def same(actual, expected, label):
    if actual != expected:
        raise ValueError(f'{label}: {actual!r} != {expected!r}')


def text(node):
    return ' '.join(node.get_text(' ', strip=True).split())


def rows(document, anchor):
    return [[text(cell) for cell in row.select('td')]
            for row in document.select(f'#{anchor} tbody tr')]


def numeric(document, anchor, skip=1):
    return [[int(s.replace(',', '').replace('−', '-')) for s in row[skip:]]
            for row in rows(document, anchor)]


def require_text(node, *values):
    body = text(node)
    for value in values:
        if value not in body:
            raise ValueError(f'missing text: {value}')


def verify_links(doc, pilot):
    ids = [i['id'] for i in doc.select('[id]')]
    same(len(ids), len(set(ids)), 'unique anchors')
    same([i['id'] for i in doc.select('main > h2')], SECTIONS, 'chapters')
    same([i['href'] for i in doc.select('#TOC a')], ['#' + s for s in SECTIONS], 'contents')
    same(len(doc.select('table')), 11, 'tables')
    same(len(doc.select('math[display="block"]')), 6, 'display equations')
    for link in doc.select('a[href],link[href],img[src]'):
        u = urlsplit(link.get('href') or link['src'])
        if u.netloc:
            same((u.scheme, u.netloc), ('https', 'github.com'), 'host')
            parts = u.path.strip('/').split('/')
            same(parts[:2], ['nathan-deepmm', 'axor'], 'repository')
            same(parts[3:6], [PIN, 'protocol', 'pilot'], 'implementation revision')
            target = pilot.joinpath(*parts[6:])
            if not (target.is_file() if parts[2] == 'blob' else target == pilot and parts[2] == 'tree'):
                raise ValueError(target)
        else:
            target = HERE / u.path
            if u.path and not target.is_file():
                raise FileNotFoundError(target)
            if u.fragment:
                page = BeautifulSoup(target.read_bytes(), 'html.parser') if u.path else doc
                if page.find(id=u.fragment) is None:
                    raise ValueError(u)


def verify_gas(doc, gas, log):
    [live] = [json.loads(line[4:]) for line in log.splitlines() if line.startswith('GAS ')]
    same(live, gas, 'all measured receipts')
    same(log.strip().splitlines()[-1], 'All local EVM checks passed', 'run completed')
    for marker in ('All receipt measurements match', 'Uniswap V2 core: LP mint',
                   'Six-mark vault/market lifecycle: passed', 'Order lock, source, replay'):
        same(marker in log, True, marker)

    def fields(obj):
        return sum(fields(x) for x in obj.values()) if isinstance(obj, dict) else 1

    markers = [r'Ran (\d+) tests', r'cash conservation: (\d+)', r'including fills: (\d+) books']
    counts = []
    for pattern in markers:
        match = re.search(pattern, log)
        if not match:
            raise ValueError(f'incomplete verification log: {pattern}')
        counts.append(int(match[1]))
    counts.append(fields(gas))
    same([int(row[0].split()[0]) for row in rows(doc, 'checks')], counts, 'evidence counts')
    cases = [gas['market']['32'], gas['failures']['priceTimeout'], gas['failures']['reportTimeout']]
    costs = [[case.get(k, 0) for case in cases] for k in COSTS]
    totals = [sum(column) for column in zip(*costs)]
    same(numeric(doc, 'close'), costs + [totals], 'close paths')
    expected = []
    for n in [0, 2, 8, 16, 32]:
        r = gas['market'][str(n)]
        expected.append([n, r['open'], r['renew'], r['closeAndDetach'], sum(r.get(k, 0) for k in COSTS)])
    same(numeric(doc, 'seats', 0), expected, 'seat costs')
    books = [('staggered', '2'), ('staggered', '32'), ('tied', '32'), ('miss', '32'), ('staggered', '128')]
    same(numeric(doc, 'matchcost'), [[gas['auctions'][s][n][k] for k in ('tree', 'volume', 'scan')]
                                     for s, n in books], 'matcher costs')
    same(gas['holders']['1'], gas['holders']['1024'], 'holder receipts')
    section = ' '.join(text(i) for i in doc.select('#scale ~ p, #scale ~ div'))
    batch = [gas['flows']['enqueue'], gas['queues'], gas['flows']['claim']]
    for x in [*batch, sum(batch), gas['holders']['1'],
              *(gas['prefix']['1048576'][k] for k in ('cold', 'full', 'read'))]:
        same(f'{x:,}' in section, True, f'scale: {x}')
    return counts, totals


def verify_examples(doc, pilot):
    # Import only from an explicitly selected, reviewed checkout.
    sys.path.insert(0, str(pilot))
    Market = import_module('model').Market
    replay = import_module('replay').replay
    stress_model = import_module('stress')
    read_marks, screen = stress_model.read_marks, stress_model.screen
    vault = import_module('vault_model')
    convert, Order = vault.convert, vault.Order

    balances = []
    states = replay(json.loads((pilot / 'examples/coupon.json').read_text()))
    for i in (1, 3, 7, 9, 10):
        state = states[i]
        cash = state['cash']
        row = [state['seats'].get(who, [0])[0] + cash.get(who, 0) for who in ('Maya', 'Ben')]
        row += [state['escrow'], state['sponsor'] + cash.get('sponsor', 0),
                cash.get('relay', 0) + cash.get('backup', 0)]
        same(sum(row), 714, 'coupon conservation')
        balances.append(row)
    same(numeric(doc, 'coupon'), balances, 'coupon ledger')
    same(states[-1]['withdrawn'], {'Maya': 494, 'Ben': 193}, 'withdrawals')
    same(states[-1]['cash'], {'relay': 7, 'backup': 7, 'sponsor': 13}, 'operating cash')
    signed = []
    for rate in (365, -365):
        m = Market(start=86400, step=86400, rounds=2, shortBps=2500, fee=0, eventMax=0)
        m.place(0, 'long', True, rate, 1, 100000)
        m.place(0, 'short', False, rate, 1, 25000)
        for k, price in enumerate((100000, 125000), 1):
            m.mark(k * 86400, k, price)
            m.advance(k * 86400, k, 'relay')
        r = m.settlements[2]
        signed.append([r.funding, r.raw, r.paid, r.shortfall])
    same(numeric(doc, 'signed'), signed, 'signed transfer')
    with (pilot / 'examples/synthetic.csv').open() as f:
        grid, marks = read_marks(f)
    stress = []
    for stride in (1, 2):
        for bps in (2500, 5000):
            r = screen(grid, marks, stride, bps)
            stress.append([f"{r['seconds']//86400} day" + ('s' if stride > 1 else ''), f'{bps//100}%'] +
                          [f'{r[k]:,}' for k in ('tested', 'missing', 'clipped', 'maxUnpaid', 'noRematch')])
    same(rows(doc, 'stress'), stress, 'stress screen')
    for end, gap in ((124, 0), (125, 0), (140, 15)):
        r = screen(86400, [100, end], 1, 2500)
        same((r['maxUnpaid'], r['noRematch']), (gap, 1), 'one-lot example')
    reqs = rows(doc, 'flows')
    orders = [Order(int(row[0].split()[1]), int(row[1].split()[0])) for row in reqs]
    v = convert(90, 100, exits=orders[:2], deposits=orders[2:])
    same((v.assets, v.supply, v.payouts, v.issues), (90, 100, (18, None), (20, None)), 'conversion')
    same([row[2].split()[0] for row in reqs], ['Reserve', 'Return', 'Issue', 'Refund'], 'batch actions')
    full = convert(15, 16, exits=[Order(1, 0)] * 16, deposits=[Order(1, 0)] * 16)
    same((full.payouts, full.issues), ((1,) * 15 + (0,), (None,) * 16), 'remainder order')

    def out(x, a, b):
        return x * 997 * b // (1000 * a + 997 * x)

    a = b = 400000
    pool = [[a, b, 0]]
    bought = out(10000, a, b)
    a, b = a + 10000, b - bought
    pool.append([a, b, bought])
    give = bought // 2
    cash = out(give, b, a)
    remaining = bought - give
    pool.append([a - cash, b + give, remaining])
    same(numeric(doc, 'pair'), pool, 'V2 reserves')
    backing = 1000000 + 10000 * (95 - 100 + 3)
    final = remaining * backing // 1000000
    require_text(doc.select_one('.cover'), *[f'{x:,}' for x in (bought, give, remaining)])
    require_text(doc, f'{backing:,} backing', f'{cash:,} atoms', f'{final:,} atoms',
                 f'{cash + final:,} against 10,000', f'a loss of {10000 - cash - final}')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('engine', type=Path, help='trusted implementation Git root')
    p.add_argument('log', type=Path, help='combined output of npm run verify')
    args = p.parse_args()
    root = args.engine.resolve()
    pilot = root / 'protocol' / 'pilot'
    git = ['git', '-C', str(root)]
    same(subprocess.check_output(git + ['rev-parse', 'HEAD'], text=True).strip(), PIN, 'engine pin')
    same(subprocess.check_output(git + ['status', '--porcelain', '--', 'protocol/pilot']), b'', 'pilot status')
    subprocess.run(['sh', str(HERE / 'build.sh'), '--check'], check=True)
    doc = BeautifulSoup((HERE / 'AxorBlackPaper.html').read_bytes(), 'html.parser')
    verify_links(doc, pilot)
    verify_examples(doc, pilot)
    counts, totals = verify_gas(doc, json.loads((pilot / 'examples/gas.json').read_text()), args.log.read_text())
    print('Reader, links, model examples and receipt tables match:', counts, totals)


if __name__ == '__main__':
    main()
