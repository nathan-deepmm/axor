# AXOR C1 • local checkpoint pilot

One market accepts funded long and short orders. At each checkpoint it settles the old positions, pays the relay, then matches the next interval. A rolling vault participates as **one** account. ERC-20 holders can trade existing shares without changing that account. New shares represent an interest in *all* accepted backing, whether or not it matches.

**Research only.** `LocalMarket` checks chain ID 31337. Use disposable accounts and test tokens only. A single fixture address supplies final observations, not a verified real-world feed. No external custodian, real bond, arbitrage guarantee, live liquidity or security audit is implied. The profile selects one fixed-limit, retained-payment variant of the [economic paper](https://axorfoundation.github.io/axor/WhitePaper/AxorWhitePaper.html#vault-accounting).

## Reproduce from this directory

Use Linux x86-64, Python 3.11 (standard library), Node 22 and npm 11. The lockfile installs the Linux x64 binary of Anvil directly; no global Foundry install, key, public RPC or fork is required. Use a clean disposable directory. Install dependencies from the lockfile before running the EVM checks.

```sh
python3 -m unittest discover -s tests -v
python3 replay.py < examples/coupon.json
python3 stress.py examples/synthetic.csv --strides 1 2 --buffers 2500 5000
npm ci --ignore-scripts --no-audit --no-fund
npm run verify
```

`npm run verify` runs Python again, compiles Solidity in memory and starts a temporary Anvil on loopback. It runs the differential and integration checks, gas sweeps and both timeout cases. It fails on any difference from [the complete receipt fixture](examples/gas.json) and prints the close and queue totals on success. `npm test` is a shorter pass without the full sweeps or fixture comparison. `npm run gas` measures the full EVM suite without enforcing the saved values; inspect any differences before changing the fixture.

Baseline: Python 3.11.15, Node 22.22.0, npm 11.12.1, solc-js 0.8.30 (IR, optimizer 200 runs, Cancun), Anvil 1.5.1 Cancun, OpenZeppelin Contracts 5.4.0, ethers 6.18.0 and Uniswap V2 core 1.0.1. See [the lockfile](package-lock.json) and [harness](local.mjs). Gas is `receipt.gasUsed` on these inputs, including transaction overhead. It is not a worst-case proof, network fee quote or oracle operating budget.

## Follow the checks

- [model.py](model.py) is the integer ledger. [replay.py](replay.py) consumes a configuration and an ordered action list. Use integer-preserving JSON. A failed trace exits nonzero without partial snapshots. The Python market begins funded. The EVM sponsor must first deposit `rounds * fee` for a positive fee; the vault rejects an unfunded market.
- [coupon.json](examples/coupon.json) records a late relay and a timely partial payment. The last snapshot shows Maya withdrawing 494 and Ben 193, 13 available to the sponsor, 7 each to the two relays and no event escrow. The sponsor cash is distinct from any unused subsidy still in the market.
- [check.mjs](check.mjs) replays actual EVM action times in Python. It checks owner balances, quantities, rights, aggregate custody, deadlines and replay rejection. The Python ledger uses sorted offers. [tree.py](tree.py) independently checks volume-ranked matching against all three [Solidity algorithms](contracts/AuctionBench.sol). The [market](contracts/LocalMarket.sol) uses [paired heaps](contracts/Auction.sol), not the experimental persistent [prefix index](contracts/PrefixBench.sol).
- [vault_model.py](vault_model.py) is a conversion oracle, not a simulation of every token call. [vault-tests.mjs](vault-tests.mjs) and [pool.mjs](pool.mjs) exercise the [vault](contracts/RollingVault.sol), cancellation, delayed processing, full queues, exhausted backing, a local V2 factory/pair and transfers during unresolved payment. The direct pair calls are a test harness, not wallet or routing instructions.
- [stress.py](stress.py) reads one regular `second,price` grid of collateral atoms per lot. A blank price is missing; zero is an observed terminal price. Each overlapping pair of endpoints starts a fresh, minimally funded one-lot market with no event or relay fee. `clipped` and `noRematch` answer different questions: was the prior transfer short, and did the book fail to match again? Stride changes checkpoint spacing; intermediate points are not checkpoints. The supplied tiny series is synthetic, not a calibration.

## Interpreting gas and capacity

See [run.mjs](run.mjs) and [gas.json](examples/gas.json). `publish`, `renewMark` and `closeMark` are the three mark transactions. `open`, `renew` and `closeAndDetach` are distinct advances. Add the available fields from `stopAll` through `relayPull` inclusive for the end-to-end close: this includes participant calls, a final mark if present, report if present, resolution and all withdrawals, including operating balances accumulated earlier. It excludes setup, earlier rounds, failed calls and off-chain work. `failures` repeats the 32-seat book separately without the last price or without payment evidence. Both runs verify the deadline, rights pot, final payout rate and zero remaining market custody. An expected rejection via `staticCall` is not a gas receipt.

`holders` measures one market advance with identical seats, excluding distribution. `queues` measures one processing call for the 16+16 queue; `flows.enqueue` and `flows.claim` are separate totals for the same requests, not a second market advance. In the isolated matcher tests `tree` means heaps, `volume` an augmented AVL tree and `scan` repeated best-pair search. Larger synthetic books do not raise the 32-seat market cap.

The vault accepts a maximum of 16 requests of each kind in an eligible batch. A request can interrupt renewal even if later cancelled. Reserved rounds allow a later posting, not a guaranteed fill. Unresolved retained rights delay primary conversion. Anyone may trigger due work; no one is guaranteed to do so. Before considering real funds, specify independent evidence and dispute resolution, review fallback economics, test service under congestion, calibrate collateral and funding on licensed observations, and obtain independent contract and economic reviews.
