// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {Test} from "forge-std/Test.sol";
import {SimpleToken} from "../src/SimpleToken.sol";
import {Vault, IERC20Like} from "../src/Vault.sol";

/// The handler constrains what the fuzzer can do, so calls are meaningful (valid actors, bounded amounts).
contract VaultHandler is Test {
    Vault public vault;
    SimpleToken public token;
    address[] public actors;
    uint256 public ghostDeposited;
    uint256 public ghostWithdrawn;

    constructor(Vault vault_, SimpleToken token_) {
        vault = vault_;
        token = token_;
        for (uint160 i = 0; i < 3; i++) {
            actors.push(address(uint160(0xA11CE) + i));
        }
    }

    function actorCount() external view returns (uint256) {
        return actors.length;
    }

    function deposit(uint256 actorSeed, uint256 amount) external {
        address a = actors[actorSeed % actors.length];
        amount = bound(amount, 0, 1_000 ether);
        token.mint(a, amount);
        vm.startPrank(a);
        token.approve(address(vault), amount);
        vault.deposit(amount);
        vm.stopPrank();
        ghostDeposited += amount;
    }

    function withdraw(uint256 actorSeed, uint256 amount) external {
        address a = actors[actorSeed % actors.length];
        amount = bound(amount, 0, vault.balances(a));
        vm.prank(a);
        vault.withdraw(amount);
        ghostWithdrawn += amount;
    }
}

contract VaultInvariantTest is Test {
    SimpleToken token;
    Vault vault;
    VaultHandler handler;

    function setUp() public {
        token = new SimpleToken("Test", "TST");
        vault = new Vault(IERC20Like(address(token)));
        handler = new VaultHandler(vault, token);
        targetContract(address(handler));
    }

    /// The vault's token balance must always equal its internal accounting.
    function invariant_TokenBalanceMatchesAccounting() public view {
        assertEq(token.balanceOf(address(vault)), vault.totalDeposits());
    }

    /// Everything deposited minus everything withdrawn equals what the vault says it holds.
    function invariant_GhostVariablesMatch() public view {
        assertEq(handler.ghostDeposited() - handler.ghostWithdrawn(), vault.totalDeposits());
    }

    /// Per-user accounting must add up to the vault's total. This is the invariant that catches a missing
    /// `balances[msg.sender] -= amount` (the two invariants above only look at totals and would NOT).
    function invariant_SumOfUserBalancesEqualsTotalDeposits() public view {
        uint256 sum;
        for (uint256 i = 0; i < handler.actorCount(); i++) {
            sum += vault.balances(handler.actors(i));
        }
        assertEq(sum, vault.totalDeposits());
    }
}
