// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity 0.8.30;
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";

/// Gas fixture only: create many positive ERC-20 balances, not lifelike traders.
contract TestHolders {
    function distribute(IERC20 shares, uint256 first, uint256 n) external {
        require(block.chainid == 31337 && n <= 256);
        for (uint256 i; i < n; ++i) {
            require(shares.transferFrom(msg.sender, address(uint160(0x100000 + first + i)), 1));
        }
    }
}
