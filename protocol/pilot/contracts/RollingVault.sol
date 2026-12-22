// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity ^0.8.30;

import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {IERC20Metadata} from "@openzeppelin/contracts/token/ERC20/extensions/IERC20Metadata.sol";
import {SafeERC20} from "@openzeppelin/contracts/token/ERC20/utils/SafeERC20.sol";
import {Math} from "@openzeppelin/contracts/utils/math/Math.sol";
import {ReentrancyGuard} from "@openzeppelin/contracts/utils/ReentrancyGuard.sol";

interface IVaultMarket {
    function funded() external view returns (bool);
    function asset() external view returns (address);
    function next() external view returns (uint32);
    function rounds() external view returns (uint32);
    function lockTime() external view returns (uint256);
    function fee() external view returns (uint64);
    function quotes(uint32 k) external view returns (uint64 published, uint64 price);
    function active(address) external view returns (bool);
    function stake(address) external view returns (uint256);
    function quantity(address) external view returns (uint32);
    function cash(address) external view returns (uint256);
    function pendingRights(address) external view returns (bool);
    function rights(address) external view returns (uint32, uint32);
    function collectEvent() external;
    function withdraw() external;
    function place(bool isLong, int16 limit, uint32 maxLots, uint96 amount) external;
    function stop() external;
}

/// @notice C1 local pilot. One standing fixed-limit seat; retained event proceeds.
/// Shares use collateral decimals and start at 1:1. No conversion or transfer fee.
/// Not ERC-4626/7540. Relays pay their own gas. Only exact-transfer assets supported.
contract RollingVault is ERC20, ReentrancyGuard {
    using SafeERC20 for IERC20;

    IVaultMarket public immutable market;
    IERC20 public immutable asset;
    bool public immutable isLong;
    int16 public immutable limit;
    uint32 public immutable maxLots;
    uint8 private immutable _scale;

    // Separate queues: deposits cannot occupy exit slots. No walk of past holders.
    uint256 public constant MAX_PER_SIDE = 16;
    uint256 public constant MAX_SUPPLY = type(uint128).max;
    uint32 public batchRound;
    bool public failed;
    uint256 public idle;             // local shareholder backing, never balanceOf(this)
    uint256 public pendingAssets;    // escrow, not yet priced
    uint256 public lockedShares;     // still in supply and participating
    uint256 public reservedAssets;   // funded exits and refunds
    uint256 public claimableShares;  // issued shares and returned exit requests

    enum State { None, Pending, Assets, Shares, Claimed }
    struct Request {
        address owner;
        uint32 round;
        bool deposit;
        State state;
        address receiver;
        uint128 amount;
        uint256 minimum;
        uint256 output;
    }
    uint256 public lastId;
    mapping(uint256 => Request) public requests;
    uint256[] public deposits;
    uint256[] public exits;

    event Requested(uint256 indexed id, uint32 indexed round, address indexed owner,
                    address receiver, bool deposit, uint256 amount, uint256 minimum);
    event Cancelled(uint256 indexed id);
    event Ready(uint256 indexed id, address indexed receiver, bool shares, uint256 amount, bool refund);
    event Claimed(uint256 indexed id);
    event Priced(uint32 indexed round, uint256 assets, uint256 supply, bool ended);
    event Posted(uint32 indexed round, uint96 amount);
    event FinalExit(address indexed owner, address indexed receiver, uint256 shares, uint256 assets);
    event Exhausted();

    error InvalidRequest();
    error WrongTime();
    error BatchFull();
    error Unsettled();
    error WrongReceipt();
    error InsufficientBacking();

    constructor(IVaultMarket market_, bool long_, int16 limit_, uint32 lots_)
        ERC20(long_ ? "Axor Rolling Long" : "Axor Rolling Short", long_ ? "axLONG" : "axSHORT")
    {
        // Without funding a positive-fee market can miss the first lock and
        // never advance. Do not allow a vault to escrow money against it.
        if (!market_.funded() || lots_ == 0 || limit_ < -10000 || limit_ > 10000) revert InvalidRequest();
        market = market_;
        asset = IERC20(market_.asset());
        _scale = IERC20Metadata(address(asset)).decimals();
        isLong = long_;
        limit = limit_;
        maxLots = lots_;
    }

    function decimals() public view override returns (uint8) { return _scale; }

    /// Ledger only, not a conversion quote. Contingent rights are separate on market.
    function backing() external view returns (uint256) {
        return idle + market.stake(address(this)) + market.cash(address(this));
    }

    function counts() external view returns (uint256 entries, uint256 redemptions) {
        return (deposits.length, exits.length);
    }

    /// The named round's lock is the deadline. No roll-forward to another batch.
    function requestDeposit(uint32 round, uint96 amount, uint256 minShares, address receiver)
        external nonReentrant returns (uint256 id)
    {
        id = _enqueue(round, amount, minShares, receiver, true);
        uint256 before = asset.balanceOf(address(this));
        asset.safeTransferFrom(msg.sender, address(this), amount);
        if (asset.balanceOf(address(this)) != before + amount) revert WrongReceipt();
        pendingAssets += amount;
    }

    function requestRedeem(uint32 round, uint128 shares, uint256 minAssets, address receiver)
        external nonReentrant returns (uint256 id)
    {
        id = _enqueue(round, shares, minAssets, receiver, false);
        _transfer(msg.sender, address(this), shares);
        lockedShares += shares;
    }

    function _checkOpen(uint32 round) private view {
        if (round == 0 || market.next() != round || block.timestamp >= market.lockTime()) revert WrongTime();
    }

    function _enqueue(uint32 round, uint128 amount, uint256 minimum, address receiver, bool deposit)
        private returns (uint256 id)
    {
        if (failed || amount == 0 || receiver == address(0) || receiver == address(this)) revert InvalidRequest();
        _checkOpen(round);
        // Reserve alternate rounds for re-entry. Otherwise a tiny request, even
        // one that is later cancelled, could force nonrenewal at EVERY mark.
        if (round != 1 && round != market.rounds() && (round < 4 || round % 2 != 0)) revert WrongTime();
        if (batchRound == 0) {
            batchRound = round;
            // The stop is irrevocable even if every request is later cancelled.
            if (market.active(address(this))) market.stop();
        } else if (batchRound != round) revert Unsettled();
        uint256[] storage queue = deposit ? deposits : exits;
        if (queue.length == MAX_PER_SIDE) revert BatchFull();
        id = ++lastId;
        queue.push(id);
        requests[id] = Request(msg.sender, round, deposit, State.Pending, receiver, amount, minimum, 0);
        emit Requested(id, round, msg.sender, receiver, deposit, amount, minimum);
    }

    function cancel(uint256 id) external nonReentrant {
        Request storage r = requests[id];
        if (r.state != State.Pending || r.owner != msg.sender) revert InvalidRequest();
        _checkOpen(r.round);
        // Free capacity without changing the order used for last-unit ties.
        uint256[] storage queue = r.deposit ? deposits : exits;
        uint256 i;
        while (queue[i] != id) ++i;
        for (; i + 1 < queue.length; ++i) queue[i] = queue[i + 1];
        queue.pop();
        emit Cancelled(id);
        _ready(id, 0, true);
    }

    // No recipient calls during processing. Rejections return the input to its owner.
    function _ready(uint256 id, uint256 output, bool refund) private {
        Request storage r = requests[id];
        if (r.deposit) pendingAssets -= r.amount;
        else lockedShares -= r.amount;
        if (refund) {
            r.receiver = r.owner;
            output = r.amount;
        }
        bool shares = r.deposit != refund;
        if (shares) claimableShares += output;
        else reservedAssets += output;
        r.output = output;
        r.state = shares ? State.Shares : State.Assets;
        emit Ready(id, r.receiver, shares, output, refund);
    }

    /// Any caller may deliver a ready claim, only to its recorded recipient.
    function claim(uint256 id) external nonReentrant {
        Request storage r = requests[id];
        State state = r.state;
        if (state != State.Assets && state != State.Shares) revert InvalidRequest();
        r.state = State.Claimed;
        if (state == State.Shares) {
            claimableShares -= r.output;
            _transfer(address(this), r.receiver, r.output);
        } else {
            reservedAssets -= r.output;
            if (r.output != 0) asset.safeTransfer(r.receiver, r.output);
        }
        emit Claimed(id);
    }

    // The outcome of this request's round is immutable. Delaying processing past
    // a later shutdown must never turn an earlier valid issuance into a refund.
    function _closedAt(uint32 round) private view returns (bool) {
        (, uint64 p) = market.quotes(round);
        return round == market.rounds() || p == 0;
    }

    /// Terminal refunds need neither event finality nor a new mark. Exits stay locked.
    function refundEndedDeposits() external nonReentrant {
        if (market.next() != 0 || deposits.length == 0 || !_closedAt(batchRound)) revert WrongTime();
        _entries(0, 0, true);
        if (exits.length == 0) batchRound = 0;
    }

    /// Stop -> checkpoint -> pull released balances -> one pre-flow ratio.
    /// Delay cannot change the ratio: no new seat until this batch is complete.
    function process() external nonReentrant {
        uint32 round = batchRound;
        uint32 next = market.next();
        if (round == 0 || (next != 0 && next <= round)) revert WrongTime();
        _release();
        uint256 a = idle;
        uint256 h = totalSupply();
        if (h == 0 && a != 0) revert Unsettled();
        bool closed = _closedAt(round);
        emit Priced(round, a, h, closed);
        if (h != 0 && a == 0) _fail();
        _exits(a, h);
        // A full old-cohort exit closes this batch. A fresh cohort must wait.
        _entries(a, h, closed || failed || (h != 0 && totalSupply() == 0));
        batchRound = 0;
    }

    function _exits(uint256 a, uint256 h) private {
        uint256 n = exits.length;
        uint256[] memory payout = new uint256[](n);
        uint256[] memory remainder = new uint256[](n);
        uint256 retiring;
        uint256 due;
        for (uint256 i; i < n; ++i) {
            Request storage r = requests[exits[i]];
            payout[i] = Math.mulDiv(r.amount, a, h);
            if (payout[i] < r.minimum) continue;
            retiring += r.amount;
            due += payout[i];
            remainder[i] = mulmod(r.amount, a, h);
        }
        if (h != 0 && retiring == h) {
            // Largest remainder; first surviving request wins a tie. At most n-1 units.
            assert(a - due < n);
            while (due < a) {
                uint256 best;
                for (uint256 i = 1; i < n; ++i) {
                    if (remainder[i] > remainder[best]) best = i;
                }
                remainder[best] = 0;
                ++payout[best];
                ++due;
            }
        }
        idle -= due;
        if (retiring != 0) _burn(address(this), retiring);
        for (uint256 i; i < n; ++i) {
            uint256 id = exits[i];
            _ready(id, payout[i], payout[i] < requests[id].minimum);
        }
        delete exits;
    }

    function _entries(uint256 a, uint256 h, bool closed) private {
        for (uint256 i; i < deposits.length; ++i) {
            uint256 id = deposits[i];
            Request storage r = requests[id];
            uint256 out;
            if (!closed) {
                // uint96 input * uint128 capped supply fits even at one unit of NAV backing.
                out = h == 0 ? r.amount : uint256(r.amount) * h / a;
            }
            bool reject = out == 0 || out < r.minimum || out > MAX_SUPPLY - totalSupply();
            if (!reject) {
                idle += r.amount;
                _mint(address(this), out);
            }
            _ready(id, out, reject);
        }
        delete deposits;
    }

    /// Fixed amount fallback: only post known backing at a later eligible lock.
    /// Local excess above the market's uint96 ticket stays idle. Market protects 2F.
    function post() external nonReentrant {
        uint32 round = market.next();
        if (failed || batchRound != 0 || round >= market.rounds()) revert WrongTime();
        _checkOpen(round);
        _release();
        uint96 amount = uint96(Math.min(idle, type(uint96).max));
        if (amount <= 2 * uint256(market.fee())) revert InsufficientBacking();
        idle -= amount;
        uint256 before = asset.balanceOf(address(this));
        asset.forceApprove(address(market), amount);
        market.place(isLong, limit, maxLots, amount);
        if (asset.balanceOf(address(this)) + amount != before) revert WrongReceipt();
        emit Posted(round, amount);
    }

    // Never value held lots, a resting offer, or conditional/uncollected rights.
    function _release() private {
        address self = address(this);
        if (market.active(self) || market.stake(self) != 0 || market.quantity(self) != 0) revert Unsettled();
        (uint32 longs, uint32 shorts) = market.rights(self);
        if (longs != 0 || shorts != 0) {
            market.collectEvent(); // market rejects if not final, including during a price timeout
            (longs, shorts) = market.rights(self);
        }
        if (longs != 0 || shorts != 0 || market.pendingRights(self)) revert Unsettled();
        uint256 amount = market.cash(self);
        if (amount != 0) {
            uint256 before = asset.balanceOf(self);
            market.withdraw();
            if (asset.balanceOf(self) != before + amount || market.cash(self) != 0) revert WrongReceipt();
            idle += amount;
        }
    }

    function _fail() private {
        if (!failed) {
            failed = true;
            emit Exhausted();
        }
    }

    /// After queued exits, each final pull is its own conversion; last gets all dust.
    /// A fully released zero balance also permits retirement without another mark.
    function redeemFinal(uint128 shares, uint256 minAssets, address receiver)
        external nonReentrant returns (uint256 amount)
    {
        if (batchRound != 0) revert Unsettled();
        if (shares == 0 || shares > balanceOf(msg.sender) || receiver == address(0) || receiver == address(this)) {
            revert InvalidRequest();
        }
        _release();
        if (idle == 0) _fail();
        else if (market.next() != 0) revert WrongTime();
        amount = Math.mulDiv(shares, idle, totalSupply());
        if (amount < minAssets) revert InsufficientBacking();
        idle -= amount;
        _burn(msg.sender, shares);
        if (amount != 0) asset.safeTransfer(receiver, amount);
        emit FinalExit(msg.sender, receiver, shares, amount);
    }
}
