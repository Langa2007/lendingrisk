// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {AggregatorV3Interface} from "./interfaces/AggregatorV3Interface.sol";

/// @notice A Chainlink-style price feed you fully control, for failure-mode tests:
///         fresh updates, stale rounds, incomplete rounds, zero/negative answers, and "feed stops updating".
///         Emits the same AnswerUpdated event as a real aggregator so indexers can be tested against it.
contract MockAggregator is AggregatorV3Interface {
    struct Round {
        int256 answer;
        uint256 startedAt;
        uint256 updatedAt;
        uint80 answeredInRound;
    }

    uint8 public immutable override decimals;
    uint256 public constant override version = 4;
    string private _description;
    uint80 public latestRound;
    mapping(uint80 => Round) private _rounds;

    event AnswerUpdated(int256 indexed current, uint256 indexed roundId, uint256 updatedAt);

    error NoDataPresent();

    constructor(uint8 decimals_, string memory description_, int256 initialAnswer) {
        decimals = decimals_;
        _description = description_;
        setAnswer(initialAnswer);
    }

    function description() external view override returns (string memory) {
        return _description;
    }

    /// @notice A normal, fresh update (new round, updatedAt = now).
    function setAnswer(int256 answer) public {
        _push(answer, block.timestamp, block.timestamp, uint80(latestRound + 1));
    }

    /// @notice A new round whose data is already `ageSeconds` old (simulates a feed that stopped updating).
    function setStaleAnswer(int256 answer, uint256 ageSeconds) external {
        uint256 t = block.timestamp - ageSeconds;
        _push(answer, t, t, uint80(latestRound + 1));
    }

    /// @notice Full control, including answeredInRound < roundId (an "incomplete" round).
    function setRoundRaw(int256 answer, uint256 startedAt, uint256 updatedAt, uint80 answeredInRound) external {
        _push(answer, startedAt, updatedAt, answeredInRound);
    }

    function _push(int256 answer, uint256 startedAt, uint256 updatedAt, uint80 answeredInRound) internal {
        latestRound += 1;
        _rounds[latestRound] = Round(answer, startedAt, updatedAt, answeredInRound);
        emit AnswerUpdated(answer, latestRound, updatedAt);
    }

    function getRoundData(uint80 roundId_)
        external
        view
        override
        returns (uint80 roundId, int256 answer, uint256 startedAt, uint256 updatedAt, uint80 answeredInRound)
    {
        if (roundId_ == 0 || roundId_ > latestRound) revert NoDataPresent();
        Round memory r = _rounds[roundId_];
        return (roundId_, r.answer, r.startedAt, r.updatedAt, r.answeredInRound);
    }

    function latestRoundData()
        external
        view
        override
        returns (uint80 roundId, int256 answer, uint256 startedAt, uint256 updatedAt, uint80 answeredInRound)
    {
        Round memory r = _rounds[latestRound];
        return (latestRound, r.answer, r.startedAt, r.updatedAt, r.answeredInRound);
    }
}
