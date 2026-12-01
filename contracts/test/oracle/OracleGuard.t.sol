// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

import {Test} from "forge-std/Test.sol";
import {MockAggregator} from "../../src/MockAggregator.sol";
import {MockSequencerFeed} from "../../src/MockSequencerFeed.sol";
import {AggregatorV3Interface} from "../../src/interfaces/AggregatorV3Interface.sol";
import {OracleGuard, NaivePriceConsumer, GuardedPriceConsumer} from "../../src/OracleGuard.sol";

contract OracleGuardTest is Test {
    MockAggregator eth; // 8 decimals, like Chainlink USD feeds
    MockAggregator ref;
    MockSequencerFeed seq;
    NaivePriceConsumer naive;
    GuardedPriceConsumer guarded;

    uint256 constant HEARTBEAT = 1 hours;

    function setUp() public {
        vm.warp(1_700_000_000);
        eth = new MockAggregator(8, "ETH / USD", 2000e8);
        ref = new MockAggregator(8, "ETH / USD (reference)", 2000e8);
        seq = new MockSequencerFeed();
        naive = new NaivePriceConsumer();
        guarded = new GuardedPriceConsumer();
    }

    // ---------------------------------------------------------------- the vulnerability, demonstrated
    function test_NaiveConsumerAcceptsAThreeDayOldPrice() public {
        vm.warp(block.timestamp + 3 days); // the feed silently stopped updating
        assertEq(naive.price(eth), 2000e8, "naive consumer happily returns a 3-day-old price");
        vm.expectRevert(abi.encodeWithSelector(OracleGuard.StalePrice.selector, 3 days, HEARTBEAT));
        guarded.price(eth, HEARTBEAT);
    }

    // ---------------------------------------------------------------- staleness boundary
    function testFuzz_FreshPricesPassStalePricesRevert(uint256 age) public {
        age = bound(age, 0, 30 days);
        eth.setStaleAnswer(1900e8, age);
        if (age <= HEARTBEAT) {
            assertEq(guarded.price(eth, HEARTBEAT), 1900e8);
        } else {
            vm.expectRevert(abi.encodeWithSelector(OracleGuard.StalePrice.selector, age, HEARTBEAT));
            guarded.price(eth, HEARTBEAT);
        }
    }

    function test_PriceStaysValidUntilExactlyTheHeartbeat() public {
        vm.warp(block.timestamp + HEARTBEAT);
        assertEq(guarded.price(eth, HEARTBEAT), 2000e8);
        vm.warp(block.timestamp + 1);
        vm.expectRevert();
        guarded.price(eth, HEARTBEAT);
    }

    // ---------------------------------------------------------------- broken answers and rounds
    function testFuzz_NonPositiveAnswersRevert(int256 answer) public {
        answer = bound(answer, type(int256).min, 0);
        eth.setAnswer(answer);
        vm.expectRevert(abi.encodeWithSelector(OracleGuard.InvalidAnswer.selector, answer));
        guarded.price(eth, HEARTBEAT);
    }

    function test_IncompleteRoundReverts() public {
        // roundId 2 but answeredInRound 1: the answer belongs to an earlier round
        eth.setRoundRaw(2000e8, block.timestamp, block.timestamp, 1);
        vm.expectRevert(abi.encodeWithSelector(OracleGuard.IncompleteRound.selector, uint80(2), uint80(1)));
        guarded.price(eth, HEARTBEAT);
    }

    function test_FutureTimestampReverts() public {
        eth.setRoundRaw(2000e8, block.timestamp, block.timestamp + 1 days, 2);
        vm.expectRevert(abi.encodeWithSelector(OracleGuard.FutureTimestamp.selector, block.timestamp + 1 days));
        guarded.price(eth, HEARTBEAT);
    }

    // ---------------------------------------------------------------- circuit-breaker band
    function testFuzz_BandRejectsAbsurdPrices(uint256 p) public {
        p = bound(p, 1, uint256(type(int256).max));
        eth.setAnswer(int256(p));
        if (p >= 500e8 && p <= 10_000e8) {
            assertEq(guarded.priceBounded(eth, HEARTBEAT, 500e8, 10_000e8), p);
        } else {
            vm.expectRevert(abi.encodeWithSelector(OracleGuard.PriceOutOfBounds.selector, p, 500e8, 10_000e8));
            guarded.priceBounded(eth, HEARTBEAT, 500e8, 10_000e8);
        }
    }

    // ---------------------------------------------------------------- L2 sequencer
    function test_SequencerDownThenGracePeriod() public {
        vm.warp(block.timestamp + 2 hours);
        eth.setAnswer(2000e8);
        // healthy: sequencer up for > grace
        assertEq(guarded.priceL2(eth, seq, HEARTBEAT, 1 hours), 2000e8);

        seq.setDown();
        vm.expectRevert(OracleGuard.SequencerDown.selector);
        guarded.priceL2(eth, seq, HEARTBEAT, 1 hours);

        vm.warp(block.timestamp + 10 minutes);
        seq.setUp(); // recovered, but prices may still be stale/volatile
        eth.setAnswer(2000e8);
        vm.expectRevert(abi.encodeWithSelector(OracleGuard.GracePeriodNotOver.selector, 0, 1 hours));
        guarded.priceL2(eth, seq, HEARTBEAT, 1 hours);

        vm.warp(block.timestamp + 1 hours + 1);
        eth.setAnswer(2000e8);
        assertEq(guarded.priceL2(eth, seq, HEARTBEAT, 1 hours), 2000e8);
    }

    // ---------------------------------------------------------------- two-source deviation check
    function testFuzz_ReferenceDeviation(uint256 refPrice) public {
        refPrice = bound(refPrice, 1000e8, 4000e8);
        ref.setAnswer(int256(refPrice));
        uint256 diff = refPrice > 2000e8 ? refPrice - 2000e8 : 2000e8 - refPrice;
        if (diff * 10_000 <= refPrice * 100) { // within 1%
            assertEq(guarded.priceVsReference(eth, ref, HEARTBEAT, 100), 2000e8);
        } else {
            vm.expectRevert(abi.encodeWithSelector(OracleGuard.SourcesDisagree.selector, 2000e8, refPrice, 100));
            guarded.priceVsReference(eth, ref, HEARTBEAT, 100);
        }
    }

    // ---------------------------------------------------------------- the mock behaves like a real aggregator
    function test_RoundIdsIncreaseAndHistoryIsReadable() public {
        uint80 before = eth.latestRound();
        eth.setAnswer(2100e8);
        eth.setAnswer(2200e8);
        assertEq(eth.latestRound(), before + 2);
        (, int256 a1,,,) = eth.getRoundData(before + 1);
        (uint80 id,,,,) = eth.latestRoundData();
        assertEq(a1, 2100e8);
        assertEq(id, before + 2);
        vm.expectRevert(MockAggregator.NoDataPresent.selector);
        eth.getRoundData(before + 3);
    }

    function test_EmitsAnswerUpdatedLikeARealAggregator() public {
        vm.expectEmit(true, true, false, true);
        emit MockAggregator.AnswerUpdated(2500e8, eth.latestRound() + 1, block.timestamp);
        eth.setAnswer(2500e8);
    }
}
