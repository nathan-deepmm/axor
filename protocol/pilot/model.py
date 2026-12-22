"""AXOR C1 reference ledger. One instance, one collateral unit, no chain calls.

Names are opaque owner labels. Placement models an exact external deposit;
withdrawal is the only external outflow. The sponsor starts fully funded.
Time is supplied by the trace, in nondecreasing integer seconds. Only final
fixtures can be published, directly into their own market's archive.
"""

from dataclasses import dataclass
from types import MappingProxyType

BPS = 10_000
YEAR = 365 * 86_400
U32 = 2**32 - 1
U64 = 2**64 - 1
U96 = 2**96 - 1
MAX_LOCKED = 2**112 - 1
MAX_SEATS = 32
SPONSOR = "sponsor"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def integer(value, low, high, name):
    # In Python bool is a subclass of int, but not a C1 integer.
    require(type(value) is int and low <= value <= high, f"invalid {name}")


def label(value):
    require(type(value) is str and value.strip(), "expected a nonempty label")


@dataclass(frozen=True)
class Terms:
    start: int
    step: int
    rounds: int
    fee: int
    shortBps: int
    eventMax: int

    def __post_init__(self):
        integer(self.rounds, 2, 10_000, "rounds")
        integer(self.step, 60, YEAR, "step")
        require(self.step % 4 == 0, "step must be divisible by four")
        # The first order lock and the last evidence deadline must both fit.
        integer(self.start, self.step // 4, U64 - (self.rounds + 1) * self.step, "start")
        integer(self.fee, 0, U64, "fee")
        integer(self.shortBps, 1, BPS, "shortBps")
        integer(self.eventMax, 0, U64, "eventMax")

    def time(self, k):
        integer(k, 1, self.rounds, "round")
        return self.start + (k - 1) * self.step

    def short_margin(self, price):
        return (price * self.shortBps + BPS - 1) // BPS


@dataclass(frozen=True)
class Mark:
    observed: int
    published: int
    price: int


@dataclass(frozen=True)
class Report:
    published: int
    paid: int
    proof: str


@dataclass
class Seat:
    id: int
    is_long: bool
    limit: int
    max_lots: int
    budget: int
    lots: int = 0
    stopping: bool = False


@dataclass(frozen=True)
class Settlement:
    """Audit record for an accepted mark. Monetary moves are signed per lot."""

    old_matched: int
    funding: int
    raw: int
    paid: int
    weight: int
    unit_fee: int
    subsidy: int

    @property
    def shortfall(self):
        return abs(self.raw - self.paid) * self.old_matched


def _clear(offers):
    """Cross sorted lists in chunks, never expanding a uint32 quantity."""
    bids = sorted(((s, q) for s, q in offers if s.is_long), key=lambda x: (-x[0].limit, x[0].id))
    asks = sorted(((s, q) for s, q in offers if not s.is_long), key=lambda x: (x[0].limit, x[0].id))
    i = j = rate = matched = 0
    while i < len(bids) and j < len(asks):
        bid, demand = bids[i]
        ask, supply = asks[j]
        if bid.limit < ask.limit:
            break
        size = min(demand - bid.lots, supply - ask.lots)
        bid.lots += size
        ask.lots += size
        matched += size
        rate = ask.limit  # asks are ascending; this is the marginal accepted ask
        if bid.lots == demand:
            i += 1
        if ask.lots == supply:
            j += 1
    return rate, matched


class Market:
    def __init__(self, **config):
        self.terms = Terms(**config)
        self.now = 0
        self.next = 1
        self.price = self.rate = self.matched = self.funding = 0
        self.sponsor = self.terms.rounds * self.terms.fee
        self.escrow = 0
        self.event_paid = None  # zero is a final outcome, not a missing report
        self._report = None
        self._marks: dict[int, Mark] = {}
        self.settlements: dict[int, Settlement] = {}
        self._last_id = 0
        self.seats: dict[str, Seat] = {}
        self.cash: dict[str, int] = {}
        self.rights: dict[str, tuple[int, int]] = {}
        self.withdrawn: dict[str, int] = {}

    @property
    def marks(self):
        return MappingProxyType(self._marks)

    @property
    def report_fixture(self):
        return self._report

    @property
    def lock_time(self):
        return self.terms.time(self.next) - self.terms.step // 4 if self.next else 0

    def _time(self, now):
        # Commit the new clock only after all preconditions of an action pass.
        integer(now, self.now, U64, "time")

    def _current(self, k):
        t = self.terms.time(k)
        require(k == self.next, "not the next round")
        return t

    def _credit(self, owner, amount):
        if amount:
            self.cash[owner] = self.cash.get(owner, 0) + amount

    def _release(self, owner):
        self._credit(owner, self.seats.pop(owner).budget)

    def place(self, now, owner, is_long, limit, max_lots, amount):
        self._time(now)
        label(owner)
        require(now < self.lock_time and self.next < self.terms.rounds, "entries closed")
        require(type(is_long) is bool, "invalid side")
        integer(limit, -BPS, BPS, "limit")
        integer(max_lots, 1, U32, "maxLots")
        integer(amount, 2 * self.terms.fee + 1, U96, "amount")
        require(owner not in self.seats, "already seated")
        require(len(self.seats) < MAX_SEATS and self._last_id < U64, "book full")
        locked = sum(s.budget for s in self.seats.values())
        require(locked + amount <= MAX_LOCKED, "locked limit")
        self._last_id += 1
        self.seats[owner] = Seat(self._last_id, is_long, limit, max_lots, amount)
        self.now = now

    def stop(self, now, owner):
        self._time(now)
        label(owner)
        require(now < self.lock_time, "orders locked")
        seat = self.seats.get(owner)
        if seat is None or seat.stopping:
            raise ValueError("no stoppable seat")
        if seat.lots:
            seat.stopping = True
        else:
            self._release(owner)
        self.now = now

    def mark(self, now, k, price, *, observed=None):
        """Publish a final mark. The replay fixture implies the scheduled observation."""
        self._time(now)
        t = self._current(k)
        integer(price, 0, U64, "price")
        if observed is not None:
            integer(observed, t, t, "observation")
        require(t <= now < t + self.terms.step // 4, "outside publication window")
        require(k not in self._marks, "mark already archived")
        self._marks[k] = Mark(t, now, price)
        self.now = now

    def _detach(self):
        # Only the short funds the pot. Both claims survive the seat's release.
        for owner, seat in self.seats.items():
            if not seat.lots:
                continue
            if seat.is_long:
                self.rights[owner] = (seat.lots, 0)
            else:
                self.rights[owner] = (0, seat.lots)
                reserve = seat.lots * self.terms.eventMax
                seat.budget -= reserve
                self.escrow += reserve

    def _settle(self, k, price, caller):
        terms = self.terms
        funding = raw = paid = 0
        if self.matched:
            # Round toward zero *before* multiplying by each owner's quantity.
            magnitude = self.price * abs(self.rate) * terms.step // (BPS * YEAR)
            funding = -magnitude if self.rate < 0 else magnitude
            raw = price - self.price - funding
            paid = max(-self.price, min(raw, terms.short_margin(self.price)))
        weights = {
            owner: s.lots + int(k < terms.rounds or s.stopping)
            for owner, s in self.seats.items()
        }
        weight = sum(weights.values())
        unit = terms.fee // weight if weight else 0
        subsidy = terms.fee - unit * weight
        for owner, seat in self.seats.items():
            seat.budget += (paid if seat.is_long else -paid) * seat.lots
            seat.budget -= unit * weights[owner]
        self.sponsor -= subsidy
        self._credit(caller, terms.fee)
        self.funding += funding
        self.price = price
        self.settlements[k] = Settlement(self.matched, funding, raw, paid, weight, unit, subsidy)

    def _auction(self, k):
        terms = self.terms
        short_cost = terms.short_margin(self.price)
        if k + 1 == terms.rounds:
            short_cost += terms.eventMax
        offers = []
        for owner, seat in list(self.seats.items()):
            seat.lots = 0
            cost = self.price if seat.is_long else short_cost
            quantity = min(seat.max_lots, (seat.budget - 2 * terms.fee) // cost)
            if seat.stopping or quantity <= 0:
                self._release(owner)
            else:
                offers.append((seat, quantity))
        self.rate, self.matched = _clear(offers)

    def advance(self, now, k, caller):
        self._time(now)
        label(caller)
        t = self._current(k)
        mark = self._marks.get(k)
        require(now >= t, "early advance")
        require(mark is not None or now >= t + self.terms.step // 2, "awaiting mark")
        final = k == self.terms.rounds
        if final and self.terms.eventMax:
            self._detach()  # before the cap, even at a price timeout
        if mark is not None:
            self._settle(k, mark.price, caller)
        if final or mark is None or mark.price == 0:
            for owner in list(self.seats):
                self._release(owner)
            self._credit(SPONSOR, self.sponsor)
            self.sponsor = self.next = self.rate = self.matched = 0
        else:
            self._auction(k)
            self.next = k + 1
        self.now = now

    def report(self, now, paid, *, proof="fixture"):
        """Archive one final result, independent of the maturity relay's timing."""
        self._time(now)
        terms = self.terms
        t = terms.time(terms.rounds)
        require(terms.eventMax > 0 and self._report is None, "no report slot")
        require(t <= now < t + 2 * terms.step, "outside evidence window")
        integer(paid, 0, terms.eventMax, "event payment")
        label(proof)
        self._report = Report(now, paid, proof)
        self.now = now

    def resolve(self, now):
        self._time(now)
        require(self.escrow > 0 and self.event_paid is None, "no pending event")
        terms = self.terms
        if self._report is None:
            require(now >= terms.time(terms.rounds) + 2 * terms.step, "awaiting evidence")
            self.event_paid = terms.eventMax // 2
        else:
            self.event_paid = self._report.paid
        self.now = now

    def collect(self, now, owner):
        self._time(now)
        label(owner)
        if self.event_paid is None or owner not in self.rights:
            raise ValueError("no payable right")
        long, short = self.rights.pop(owner)
        amount = long * self.event_paid + short * (self.terms.eventMax - self.event_paid)
        self.escrow -= amount
        self._credit(owner, amount)
        self.now = now
        return amount

    def withdraw(self, now, owner):
        self._time(now)
        label(owner)
        require(owner in self.cash, "no cash")
        amount = self.cash.pop(owner)
        self.withdrawn[owner] = self.withdrawn.get(owner, 0) + amount
        self.now = now
        return amount

    def snapshot(self):
        """Detached JSON values; absent map entries have zero balance/no claim."""
        return {
            "next": self.next, "price": self.price, "rate": self.rate,
            "matched": self.matched, "funding": self.funding,
            "sponsor": self.sponsor, "escrow": self.escrow,
            "cash": self.cash.copy(),
            "seats": {name: [s.budget, s.lots] for name, s in self.seats.items()},
            "rights": {name: list(q) for name, q in self.rights.items()},
            "withdrawn": self.withdrawn.copy(),
        }
