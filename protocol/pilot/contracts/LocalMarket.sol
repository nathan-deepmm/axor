// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity 0.8.30;

import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";
import {Auction} from "./Auction.sol";

/// A source MUST supply final, reconciled observations, not pending assertions.
/// For C1 the source is a local fixture. Nothing here verifies real-world facts.
interface ICheckpointReceiver {
    function mark(uint32 k, uint64 observed, uint64 price) external;
    function report(uint64 actual, bytes32 evidence) external;
}

/// C1 research pilot; local test assets only. One market, one source, one
/// collateral, one final optional event. No owner override or external keeper loop.
contract LocalMarket is ICheckpointReceiver, ReentrancyGuard {
    using SafeERC20 for IERC20;
    uint256 public constant CAP = 32;
    uint256 private constant BPS = 10_000;
    uint256 private constant YEAR = 365 days;
    IERC20 public immutable asset;
    address public immutable source;
    address public immutable sponsor;
    uint64 public immutable start;
    uint32 public immutable step;
    uint32 public immutable rounds;
    uint64 public immutable fee;
    uint16 public immutable shortBps;
    uint64 public immutable eventMax;

    struct Seat {
        address owner;
        uint64 id;
        int16 limit;
        bool isLong;
        bool stopping;
        // second word: size and capital typically change together
        uint128 budget;
        uint32 lots;
        uint32 maxLots;
    }
    struct Quote { uint64 published; uint64 price; }
    struct Rights { uint32 longs; uint32 shorts; }
    Seat[] public seats;
    mapping(address => uint256) private slot; // array index + 1; never FIFO priority
    mapping(address => uint256) public cash;
    mapping(uint32 => Quote) public quotes;
    mapping(address => Rights) public rights;

    uint32 public next = 1;
    uint64 public price;
    int16 public rate;
    uint64 public matched;
    uint64 public lastId;
    bool public funded;
    uint112 public locked;
    int128 public funding;
    uint256 public subsidy;
    uint256 public escrow;
    bytes32 public proof;
    uint64 public reported;
    uint64 public eventPaid;
    bool public resolved;

    error InvalidTerms();
    error NotReady();
    error InvalidOrder();
    error NotSource();
    error InvalidRecord();
    error NoClaim();
    error InexactAsset();

    event Funded(uint256 budget);
    event Placed(address indexed owner, uint64 indexed id, bool isLong, int16 limit, uint32 maxLots, uint96 amount);
    event Stop(address indexed owner, uint64 indexed id, bool immediate);
    event Marked(uint32 indexed k, uint64 observed, uint64 published, uint64 price);
    event Position(uint32 indexed k, uint64 indexed id, address indexed owner, uint32 oldLots,
                   uint32 newLots, uint256 charge, uint256 budget, bool released);
    event Settled(uint32 indexed k, uint64 oldMatched, int256 carry, int256 raw, int256 paid,
                  uint256 weight, uint256 unit, address indexed relay);
    event Advanced(uint32 indexed k, bool timeout, uint64 price, int16 rate, uint64 matched, int128 funding);
    event Reported(bytes32 indexed evidence, uint64 actual);
    event Resolved(uint64 actual, bool fallbackSplit);
    event Collected(address indexed owner, uint256 amount);
    event Withdrawn(address indexed owner, uint256 amount);

    constructor(IERC20 asset_, address source_, uint64 start_, uint32 step_, uint32 rounds_,
                uint64 fee_, uint16 shortBps_, uint64 eventMax_) {
        if (block.chainid != 31337 || address(asset_).code.length == 0 || source_ == address(0)
            || step_ < 60 || step_ > YEAR || step_ % 4 != 0 || rounds_ < 2 || rounds_ > 10_000
            || shortBps_ == 0 || shortBps_ > BPS || start_ < step_ / 4
            || uint256(start_) + uint256(rounds_ + 1) * step_ > type(uint64).max) revert InvalidTerms();
        asset = asset_;
        source = source_;
        sponsor = msg.sender;
        start = start_;
        step = step_;
        rounds = rounds_;
        fee = fee_;
        shortBps = shortBps_;
        eventMax = eventMax_;
        funded = fee_ == 0;
    }

    function time(uint32 k) public view returns (uint256) {
        if (k == 0 || k > rounds) revert InvalidRecord();
        return uint256(start) + uint256(k - 1) * step;
    }

    function lockTime() public view returns (uint256) {
        return next == 0 ? 0 : time(next) - step / 4;
    }

    function fund() external nonReentrant {
        if (funded || msg.sender != sponsor || block.timestamp >= lockTime()) revert NotReady();
        subsidy = uint256(rounds) * fee;
        _pull(subsidy);
        funded = true;
        emit Funded(subsidy);
    }

    function _pull(uint256 amount) private {
        uint256 before = asset.balanceOf(address(this));
        asset.safeTransferFrom(msg.sender, address(this), amount);
        if (asset.balanceOf(address(this)) != before + amount) revert InexactAsset();
    }

    // Push once to this contract/round. The relay cannot supply an alternative quote.
    function mark(uint32 k, uint64 observed, uint64 p) external override nonReentrant {
        if (msg.sender != source) revert NotSource();
        if (k != next || observed != time(k) || quotes[k].published != 0
            || block.timestamp < observed || block.timestamp >= uint256(observed) + step / 4) {
            revert InvalidRecord();
        }
        quotes[k] = Quote(uint64(block.timestamp), p);
        emit Marked(k, observed, uint64(block.timestamp), p);
    }

    function count() external view returns (uint256) { return seats.length; }
    function active(address owner) public view returns (bool) { return slot[owner] != 0; }
    function stake(address owner) external view returns (uint256) {
        return active(owner) ? seats[slot[owner] - 1].budget : 0;
    }
    function quantity(address owner) external view returns (uint32) {
        return active(owner) ? seats[slot[owner] - 1].lots : 0;
    }

    function place(bool isLong, int16 limit, uint32 maxLots, uint96 amount) external nonReentrant {
        if (!funded || block.timestamp >= lockTime() || next == rounds) revert NotReady();
        if (active(msg.sender) || seats.length == CAP || limit < -10000 || limit > 10000
            || maxLots == 0 || amount <= 2 * uint256(fee) || lastId == type(uint64).max
            || uint256(locked) + amount > type(uint112).max) revert InvalidOrder();
        _pull(amount);
        locked += amount;
        seats.push(Seat(msg.sender, ++lastId, limit, isLong, false, amount, 0, maxLots));
        slot[msg.sender] = seats.length;
        emit Placed(msg.sender, lastId, isLong, limit, maxLots, amount);
    }

    function stop() external nonReentrant {
        if (block.timestamp >= lockTime()) revert NotReady();
        if (!active(msg.sender)) revert InvalidOrder();
        uint256 i = slot[msg.sender] - 1;
        Seat storage s = seats[i];
        if (s.stopping) revert InvalidOrder();
        emit Stop(msg.sender, s.id, s.lots == 0);
        if (s.lots == 0) {
            uint128 b = s.budget;
            locked -= uint112(b);
            _release(i, msg.sender, b);
        } else s.stopping = true;
    }

    function _release(uint256 i, address owner, uint256 b) private {
        if (b != 0) cash[owner] += b;
        delete slot[owner];
        uint256 last = seats.length - 1;
        if (i != last) {
            seats[i] = seats[last];
            slot[seats[i].owner] = i + 1;
        }
        seats.pop();
    }

    function _margin(uint256 p) private view returns (uint256) {
        return (p * shortBps + BPS - 1) / BPS;
    }

    // One transfer per lot. Signed division truncates toward zero in Solidity.
    function _settle(uint32 k, uint64 p, uint256 weight) private returns (int256 paid, uint256 unit) {
        int256 carry;
        int256 raw;
        if (matched != 0) {
            int256 old = int256(uint256(price));
            carry = old * rate * int256(uint256(step)) / int256(BPS * YEAR);
            raw = int256(uint256(p)) - old - carry;
            int256 upper = int256(_margin(price));
            paid = raw > upper ? upper : raw < -old ? -old : raw;
            // <= 10,000 intervals * uint64 max. Only accrued when there is a match.
            funding += int128(carry);
        }
        unit = weight == 0 ? 0 : fee / weight;
        subsidy -= fee - unit * weight;
        if (fee != 0) cash[msg.sender] += fee;
        emit Settled(k, matched, carry, raw, paid, weight, unit, msg.sender);
        price = p;
    }

    function advance(uint32 k) external nonReentrant {
        if (!funded || k != next || k == 0 || block.timestamp < time(k)) revert NotReady();
        Quote memory m = quotes[k];
        bool timeout = m.published == 0;
        if (timeout && block.timestamp < time(k) + step / 2) revert NotReady();
        bool finalRound = k == rounds;
        bool close = timeout || finalRound || m.price == 0;
        Seat[] memory book = seats;
        uint256 n = book.length;
        uint256 weight = 2 * uint256(matched);
        if (!finalRound) weight += n;
        else {
            // Retain old ownership even when the terminal price times out.
            for (uint256 i; i < n; ++i) {
                Seat memory s = book[i];
                if (s.stopping) ++weight;
                if (s.lots == 0 || eventMax == 0) continue;
                if (s.isLong) rights[s.owner].longs = s.lots;
                else {
                    rights[s.owner].shorts = s.lots;
                    s.budget -= uint128(s.lots) * eventMax;
                }
            }
            escrow = uint256(matched) * eventMax;
        }
        int256 paid;
        uint256 unit;
        if (!timeout) (paid, unit) = _settle(k, m.price, weight);
        Auction.Order[] memory orders = new Auction.Order[](n);
        uint256 shortCost = _margin(m.price) + (k + 1 == rounds ? eventMax : 0);
        uint256 reserve = 2 * uint256(fee);
        uint256[] memory charges = new uint256[](n);
        for (uint256 i; i < n; ++i) {
            Seat memory s = book[i];
            charges[i] = unit * (uint256(s.lots) + ((!finalRound || s.stopping) ? 1 : 0));
            int256 delta = (s.isLong ? paid : -paid) * int256(uint256(s.lots));
            int256 b = int256(uint256(s.budget)) + delta - int256(charges[i]);
            assert(b >= 0 && b <= int256(uint256(type(uint112).max)));
            s.budget = uint128(uint256(b));
            if (close || s.stopping || s.budget <= reserve) continue;
            uint256 offer = (s.budget - reserve) / (s.isLong ? m.price : shortCost);
            orders[i] = Auction.Order(s.isLong, s.limit, s.id, offer > s.maxLots ? s.maxLots : uint32(offer));
        }
        (uint32[] memory fills, int16 clearing, uint256 total) = Auction.clear(orders);
        rate = clearing;
        matched = uint64(total); // <= 32 * (2^32 - 1)
        uint256 remaining;
        // Reverse order: any seat moved into a hole is already final for this round.
        for (uint256 i = n; i != 0;) {
            --i;
            Seat memory s = book[i];
            bool release = orders[i].amount == 0;
            emit Position(k, s.id, s.owner, s.lots, fills[i], charges[i], s.budget, release);
            if (release) _release(i, s.owner, s.budget);
            else {
                remaining += s.budget;
                seats[i].budget = s.budget;
                seats[i].lots = fills[i];
            }
        }
        assert(remaining <= locked);
        locked = uint112(remaining);
        next = close ? 0 : k + 1;
        if (close && subsidy != 0) {
            cash[sponsor] += subsidy;
            subsidy = 0;
        }
        emit Advanced(k, timeout, price, rate, matched, funding);
    }

    function report(uint64 actual, bytes32 evidence) external override nonReentrant {
        if (msg.sender != source) revert NotSource();
        uint256 t = time(rounds);
        if (block.timestamp < t || block.timestamp >= t + 2 * step || proof != 0 || evidence == 0
            || eventMax == 0 || actual > eventMax) revert InvalidRecord();
        proof = evidence;
        reported = actual;
        emit Reported(evidence, actual);
    }

    function resolve() external nonReentrant {
        if (escrow == 0 || resolved) revert NoClaim();
        if (proof == 0 && block.timestamp < time(rounds) + 2 * step) revert NotReady();
        eventPaid = proof == 0 ? eventMax / 2 : reported;
        resolved = true;
        emit Resolved(eventPaid, proof == 0);
    }

    function pendingRights(address owner) external view returns (bool) {
        Rights memory r = rights[owner];
        return !resolved && (r.longs != 0 || r.shorts != 0);
    }

    function collectEvent() external nonReentrant {
        Rights memory r = rights[msg.sender];
        if (!resolved || (r.longs == 0 && r.shorts == 0)) revert NoClaim();
        delete rights[msg.sender];
        uint256 amount = uint256(r.longs) * eventPaid + uint256(r.shorts) * (eventMax - eventPaid);
        escrow -= amount;
        if (amount != 0) cash[msg.sender] += amount;
        emit Collected(msg.sender, amount);
    }

    function withdraw() external nonReentrant {
        uint256 amount = cash[msg.sender];
        if (amount == 0) revert NoClaim();
        delete cash[msg.sender];
        asset.safeTransfer(msg.sender, amount);
        emit Withdrawn(msg.sender, amount);
    }
}
