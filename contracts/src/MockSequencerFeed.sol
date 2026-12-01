// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {AggregatorV3Interface} from "./interfaces/AggregatorV3Interface.sol";

/// @notice Mimics Chainlink's L2 Sequencer Uptime Feed: answer 0 = up, 1 = down;
///         startedAt = when the CURRENT status began.
contract MockSequencerFeed is AggregatorV3Interface {
    int256 public answer; // 0 up, 1 down
    uint256 public statusStartedAt;
    uint80 public round;

    constructor() {
        _set(0);
    }

    function setDown() external {
        _set(1);
    }

    function setUp() external {
        _set(0);
    }

    function _set(int256 a) internal {
        answer = a;
        statusStartedAt = block.timestamp;
        round += 1;
    }

    function decimals() external pure override returns (uint8) {
        return 0;
    }

    function description() external pure override returns (string memory) {
        return "L2 Sequencer Uptime Status Feed";
    }

    function version() external pure override returns (uint256) {
        return 1;
    }

    function getRoundData(uint80) external view override returns (uint80, int256, uint256, uint256, uint80) {
        return (round, answer, statusStartedAt, statusStartedAt, round);
    }

    function latestRoundData() external view override returns (uint80, int256, uint256, uint256, uint80) {
        return (round, answer, statusStartedAt, statusStartedAt, round);
    }
}
