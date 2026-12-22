// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity ^0.8.30;

/// @notice C1 uniform-rate auction over the caller's funded offers.
/// @dev The market enforces its seat cap, one seat per owner and unique FIFO ids.
library Auction {
    struct Order {
        bool isLong;
        int16 limit;
        uint64 id;
        uint32 amount;
    }

    /// @return fills Lots taken from each input order, without reordering the input.
    /// @return rate Highest filled ask; zero on an empty match (check matched).
    /// @return matched Total lots per side, not the sum of both sides.
    function clear(Order[] memory orders)
        internal pure returns (uint32[] memory fills, int16 rate, uint256 matched)
    {
        uint256 n = orders.length;
        fills = new uint32[](n);
        uint256[] memory bids = new uint256[](n + 1);
        uint256[] memory asks = new uint256[](n + 1);
        uint256 nb;
        uint256 na;
        for (uint256 i; i < n; ++i) {
            Order memory o = orders[i];
            if (o.amount == 0) continue;
            // Min-heap word, most significant first: priority:16 | id:64 |
            // input index:64 (Solidity memory array length bound) | leaves:32.
            // Flip the sign bit for unsigned comparison; reverse only bid prices.
            uint16 price = uint16(o.limit) ^ 0x8000;
            uint256 priority = o.isLong ? ~price : price;
            uint256 word = (priority << 160) | (uint256(o.id) << 96) | (i << 32) | o.amount;
            if (o.isLong) bids[++nb] = word;
            else asks[++na] = word;
        }
        if (nb == 0 || na == 0) return (fills, 0, 0);
        _heapify(bids, nb);
        _heapify(asks, na);

        // Every cross removes at least one root: <= n-1 crosses, O(n log n)
        // work regardless of lot size. Asks are consumed in nondecreasing order.
        while (nb != 0 && na != 0) {
            uint256 b = uint64(bids[1] >> 32);
            uint256 a = uint64(asks[1] >> 32);
            if (orders[b].limit < orders[a].limit) break;
            uint32 bidLots = uint32(bids[1]);
            uint32 askLots = uint32(asks[1]);
            uint32 lots = bidLots < askLots ? bidLots : askLots;
            fills[b] += lots;
            fills[a] += lots;
            matched += lots;
            rate = orders[a].limit;
            nb = _consume(bids, nb, lots);
            na = _consume(asks, na, lots);
        }
    }

    function _heapify(uint256[] memory heap, uint256 size) private pure {
        for (uint256 i = size / 2; i != 0; --i) {
            _siftDown(heap, size, i, heap[i]);
        }
    }

    function _consume(uint256[] memory heap, uint256 size, uint32 lots) private pure returns (uint256) {
        if (lots < uint32(heap[1])) {
            // Subtract only from the low field. A partial root keeps priority.
            heap[1] -= lots;
            return size;
        }
        if (size > 1) _siftDown(heap, size - 1, 1, heap[size]);
        return size - 1;
    }

    function _siftDown(uint256[] memory heap, uint256 size, uint256 i, uint256 word) private pure {
        for (uint256 child = i * 2; child <= size; child = i * 2) {
            if (child < size && heap[child + 1] < heap[child]) ++child;
            if (word <= heap[child]) break;
            heap[i] = heap[child];
            i = child;
        }
        heap[i] = word;
    }
}
