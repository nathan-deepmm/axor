// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity 0.8.30;

/// Experiment ONLY. No funds, no authentication, no calls from LocalMarket.
/// A stable ordering of unit ranks on each side must already be known. Record
/// *capped* net transfers, never an uncapped price index. One index serves
/// both sides: negate the long result over the short's own rank interval.
contract PrefixBench {
    struct Sum { int128 delta; int128 weighted; }
    mapping(uint256 => Sum) private sums;
    uint256 public immutable capacity;
    uint32 public updates;
    int128 public total;

    constructor(uint256 n) {
        require(n > 0 && n <= (1 << 37));
        capacity = n;
    }

    function record(uint256 matched, int128 paid) external {
        int128 bound = int128(uint128(type(uint64).max));
        require(matched <= capacity && paid >= -bound && paid <= bound && ++updates <= 10000);
        if (matched == 0 || paid == 0) return;
        total += paid;
        // Fewer than 2^14 updates, |paid|<2^64, k<=2^37. Both sums fit int128.
        int128 weight = paid * int128(int256(matched));
        for (uint256 i = matched; i <= capacity; i += i & (~i + 1)) {
            Sum storage v = sums[i];
            v.delta += paid;
            v.weighted += weight;
        }
    }

    // History value for the first r unit ranks: sum_t paid[t]*min(r,matched[t]).
    function _prefix(uint256 r) private view returns (int256) {
        int256 large = total;
        int256 small;
        for (uint256 i = r; i != 0; i &= i - 1) {
            Sum memory v = sums[i];
            large -= v.delta;
            small += v.weighted;
        }
        return small + int256(r) * large;
    }

    function value(uint256 begin, uint256 end) external view returns (int256) {
        require(begin <= end && end <= capacity);
        return _prefix(end) - _prefix(begin);
    }
}
