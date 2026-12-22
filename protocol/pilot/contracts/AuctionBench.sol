// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity ^0.8.30;

import {Auction} from "./Auction.sol";

/// @notice Local gas comparisons, deliberately not subject to the market's seat cap.
/// All three paths start with the same calldata-to-memory conversion.
contract AuctionBench {
    function tree(Auction.Order[] calldata orders)
        external pure returns (uint32[] memory fills, int16 rate, uint256 matched)
    {
        return Auction.clear(orders);
    }

    function scan(Auction.Order[] calldata orders)
        external pure returns (uint32[] memory fills, int16 rate, uint256 matched)
    {
        return _scan(orders);
    }

    function volume(Auction.Order[] calldata orders)
        external pure returns (uint32[] memory fills, int16 rate, uint256 matched)
    {
        return _volume(orders);
    }

    // Independent O(n^2) baseline: find both best remaining offers from scratch.
    function _scan(Auction.Order[] memory orders)
        private pure returns (uint32[] memory fills, int16 rate, uint256 matched)
    {
        uint256 n = orders.length;
        fills = new uint32[](n);
        while (true) {
            uint256 b = n;
            uint256 a = n;
            for (uint256 i; i < n; ++i) {
                Auction.Order memory o = orders[i];
                if (o.amount == fills[i]) continue;
                if (o.isLong) {
                    if (b == n || o.limit > orders[b].limit ||
                        (o.limit == orders[b].limit && o.id < orders[b].id)) b = i;
                } else {
                    if (a == n || o.limit < orders[a].limit ||
                        (o.limit == orders[a].limit && o.id < orders[a].id)) a = i;
                }
            }
            if (b == n || a == n || orders[b].limit < orders[a].limit) break;
            uint32 bidLots = orders[b].amount - fills[b];
            uint32 askLots = orders[a].amount - fills[a];
            uint32 lots = bidLots < askLots ? bidLots : askLots;
            fills[b] += lots;
            fills[a] += lots;
            matched += lots;
            rate = orders[a].limit;
        }
    }

    // Two in-memory AVL trees, best price then earliest id first. Node i+1
    // corresponds to input i. Sentinel 0 has height and subtree volume zero.
    struct Node {
        Auction.Order order;
        uint256 left;
        uint256 right;
        uint256 height;
        uint256 lots;
    }

    function _volume(Auction.Order[] memory orders)
        private pure returns (uint32[] memory fills, int16 rate, uint256 matched)
    {
        Node[] memory nodes = new Node[](orders.length + 1);
        fills = new uint32[](orders.length);
        uint256 bids;
        uint256 asks;
        for (uint256 i; i < orders.length; ++i) {
            Auction.Order memory o = orders[i];
            if (o.amount == 0) continue;
            nodes[i + 1] = Node(o, 0, 0, 1, o.amount);
            if (o.isLong) bids = _insert(nodes, bids, i + 1);
            else asks = _insert(nodes, asks, i + 1);
        }
        matched = _crossing(nodes, bids, asks);
        if (matched != 0) {
            _prefix(nodes, bids, matched, fills);
            uint256 last = _prefix(nodes, asks, matched, fills);
            rate = nodes[last].order.limit;
        }
    }

    function _pull(Node[] memory nodes, Node memory n) private pure {
        Node memory l = nodes[n.left];
        Node memory r = nodes[n.right];
        n.height = 1 + (l.height > r.height ? l.height : r.height);
        n.lots = l.lots + n.order.amount + r.lots;
    }

    function _rotateLeft(Node[] memory nodes, uint256 root) private pure returns (uint256 pivot) {
        pivot = nodes[root].right;
        nodes[root].right = nodes[pivot].left;
        nodes[pivot].left = root;
        _pull(nodes, nodes[root]);
        _pull(nodes, nodes[pivot]);
    }

    function _rotateRight(Node[] memory nodes, uint256 root) private pure returns (uint256 pivot) {
        pivot = nodes[root].left;
        nodes[root].left = nodes[pivot].right;
        nodes[pivot].right = root;
        _pull(nodes, nodes[root]);
        _pull(nodes, nodes[pivot]);
    }

    function _insert(Node[] memory nodes, uint256 root, uint256 leaf) private pure returns (uint256) {
        if (root == 0) return leaf;
        Node memory n = nodes[root];
        Auction.Order memory o = nodes[leaf].order;
        bool earlier = o.limit == n.order.limit ? o.id < n.order.id
            : (o.isLong ? o.limit > n.order.limit : o.limit < n.order.limit);
        if (earlier) n.left = _insert(nodes, n.left, leaf);
        else n.right = _insert(nodes, n.right, leaf);
        _pull(nodes, n);
        Node memory l = nodes[n.left];
        Node memory r = nodes[n.right];
        if (l.height > r.height + 1) {
            if (nodes[l.right].height > nodes[l.left].height) n.left = _rotateLeft(nodes, n.left);
            return _rotateRight(nodes, root);
        }
        if (r.height > l.height + 1) {
            if (nodes[r.left].height > nodes[r.right].height) n.right = _rotateRight(nodes, n.right);
            return _rotateLeft(nodes, root);
        }
        return root;
    }

    // Count bids at or above an ask, skipping entire subtrees in O(log n).
    function _demand(Node[] memory nodes, uint256 bid, int16 price) private pure returns (uint256 lots) {
        while (bid != 0) {
            Node memory n = nodes[bid];
            if (n.order.limit >= price) {
                lots += nodes[n.left].lots + n.order.amount;
                bid = n.right;
            } else {
                bid = n.left;
            }
        }
    }

    // At ask i, min(supply through i, demand at i) is feasible. The former
    // increases and the latter never increases. Search their crossing in
    // O(log^2 n); even a partially filled marginal ask participates.
    function _crossing(Node[] memory nodes, uint256 bids, uint256 ask) private pure returns (uint256 best) {
        uint256 before;
        while (ask != 0) {
            Node memory n = nodes[ask];
            uint256 supply = before + nodes[n.left].lots + n.order.amount;
            uint256 demand = _demand(nodes, bids, n.order.limit);
            if (supply <= demand) {
                if (supply > best) best = supply;
                before = supply;
                ask = n.right;
            } else {
                if (demand > best) best = demand;
                ask = n.left;
            }
        }
    }

    // Materialize only the first q lots. Return the node containing lot q.
    // Recursion depth is bounded by AVL height, not by the number of lots.
    function _prefix(Node[] memory nodes, uint256 root, uint256 q, uint32[] memory fills)
        private pure returns (uint256)
    {
        Node memory n = nodes[root];
        uint256 left = nodes[n.left].lots;
        if (q <= left) return _prefix(nodes, n.left, q, fills);
        if (left != 0) _prefix(nodes, n.left, left, fills);
        q -= left;
        if (q <= n.order.amount) {
            fills[root - 1] = uint32(q);
            return root;
        }
        fills[root - 1] = n.order.amount;
        return _prefix(nodes, n.right, q - n.order.amount, fills);
    }
}
