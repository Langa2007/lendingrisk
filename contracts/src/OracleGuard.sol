// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {AggregatorV3Interface} from "./interfaces/AggregatorV3Interface.sol";

/// @notice The checks a lending protocol should run on every oracle read. Each one is a failure mode that has
///         caused (or nearly caused) real bad debt: stale prices, broken rounds, absurd answers, sequencer
///         downtime, and disagreement between two sources.
library OracleGuard {
    error StalePrice(uint256 age, uint256 maxAge);
    error InvalidAnswer(int256 answer);
    error IncompleteRound(uint80 roundId, uint80 answeredInRound);
    error PriceOutOfBounds(uint256 price, uint256 minPrice, uint256 maxPrice);
    error SequencerDown();
    error GracePeriodNotOver(uint256 sinceStart, uint256 gracePeriod);
    error SourcesDisagree(uint256 a, uint256 b, uint256 maxDeviationBps);
    error FutureTimestamp(uint256 updatedAt);

    /// @notice Fresh, positive, complete price (in the feed's own decimals).
    function checkedPrice(AggregatorV3Interface feed, uint256 maxAge) internal view returns (uint256) {
        (uint80 roundId, int256 answer,, uint256 updatedAt, uint80 answeredInRound) = feed.latestRoundData();
        if (answer <= 0) revert InvalidAnswer(answer);
        if (answeredInRound < roundId) revert IncompleteRound(roundId, answeredInRound);
        if (updatedAt > block.timestamp) revert FutureTimestamp(updatedAt);
        uint256 age = block.timestamp - updatedAt;
        if (age > maxAge) revert StalePrice(age, maxAge);
        return uint256(answer);
    }

    /// @notice Same, plus a circuit-breaker band (reject prices outside [minPrice, maxPrice]).
    function checkedPriceBounded(AggregatorV3Interface feed, uint256 maxAge, uint256 minPrice, uint256 maxPrice)
        internal
        view
        returns (uint256 price)
    {
        price = checkedPrice(feed, maxAge);
        if (price < minPrice || price > maxPrice) revert PriceOutOfBounds(price, minPrice, maxPrice);
    }

    /// @notice L2: refuse prices while the sequencer is down, and for `gracePeriod` seconds after it recovers.
    function checkSequencer(AggregatorV3Interface sequencerFeed, uint256 gracePeriod) internal view {
        (, int256 answer, uint256 startedAt,,) = sequencerFeed.latestRoundData();
        if (answer != 0) revert SequencerDown();
        uint256 since = block.timestamp - startedAt;
        if (since <= gracePeriod) revert GracePeriodNotOver(since, gracePeriod);
    }

    /// @notice Two independent sources must agree within `maxDeviationBps` (both normalised to the same decimals).
    function checkedPriceVsReference(
        AggregatorV3Interface primary,
        AggregatorV3Interface referenceFeed,
        uint256 maxAge,
        uint256 maxDeviationBps
    ) internal view returns (uint256 p) {
        p = checkedPrice(primary, maxAge);
        uint256 r = checkedPrice(referenceFeed, maxAge);
        uint256 diff = p > r ? p - r : r - p;
        if (diff * 10_000 > r * maxDeviationBps) revert SourcesDisagree(p, r, maxDeviationBps);
    }
}

/// @notice What many integrations actually do: read latestRoundData and trust it. Used in tests to show the failure.
contract NaivePriceConsumer {
    function price(AggregatorV3Interface feed) external view returns (uint256) {
        (, int256 answer,,,) = feed.latestRoundData();
        return uint256(answer);
    }
}

contract GuardedPriceConsumer {
    using OracleGuard for AggregatorV3Interface;

    function price(AggregatorV3Interface feed, uint256 maxAge) external view returns (uint256) {
        return OracleGuard.checkedPrice(feed, maxAge);
    }

    function priceBounded(AggregatorV3Interface feed, uint256 maxAge, uint256 lo, uint256 hi)
        external
        view
        returns (uint256)
    {
        return OracleGuard.checkedPriceBounded(feed, maxAge, lo, hi);
    }

    function priceL2(AggregatorV3Interface feed, AggregatorV3Interface sequencer, uint256 maxAge, uint256 grace)
        external
        view
        returns (uint256)
    {
        OracleGuard.checkSequencer(sequencer, grace);
        return OracleGuard.checkedPrice(feed, maxAge);
    }

    function priceVsReference(AggregatorV3Interface feed, AggregatorV3Interface ref, uint256 maxAge, uint256 devBps)
        external
        view
        returns (uint256)
    {
        return OracleGuard.checkedPriceVsReference(feed, ref, maxAge, devBps);
    }
}
