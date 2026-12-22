// SPDX-License-Identifier: LicenseRef-AXOR
pragma solidity 0.8.30;
import {ERC20} from "@openzeppelin/contracts/token/ERC20/ERC20.sol";

/// No value. Unlimited mint for local conformance traces only.
contract TestAsset is ERC20 {
    constructor() ERC20("AXOR test collateral", "TEST") { require(block.chainid == 31337); }
    function decimals() public pure override returns (uint8) { return 6; }
    function mint(address[] calldata users, uint256 amount) external {
        for (uint256 i; i < users.length; ++i) _mint(users[i], amount);
    }
}
