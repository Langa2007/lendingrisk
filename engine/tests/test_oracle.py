import json
import math
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tahadhari.oracle.config import FeedSpec, OracleConfig, RatioSpec, build_refs, load_config, normalize_symbol
from tahadhari.oracle.depeg import classify_peg, masking, peg_deviation_bps
from tahadhari.oracle.deviation import classify_deviation, deviation_bps, persistent_breach
from tahadhari.oracle.monitor import FeedSnapshot, evaluate_all, evaluate_ratio
from tahadhari.oracle.reference import HttpPriceSource, median_reference, tick_to_price, twap_tick
from tahadhari.oracle.replay import first_time, replay, synthetic_usdc_depeg, transitions
from tahadhari.oracle.score import health_score
from tahadhari.oracle.sequencer import classify_sequencer
from tahadhari.oracle.staleness import classify, estimate_heartbeat, gap_stats

NOW = 1_700_100_000


# ------------------------------------------------------------------ staleness
def test_staleness_boundaries():
    assert classify(3600, 3600) == (1.0, "ok")            # exactly the heartbeat is still fine
    assert classify(3601, 3600)[1] == "late"
    assert classify(5400, 3600)[1] == "late"              # 1.5x
    assert classify(5401, 3600)[1] == "stale"
    assert classify(3 * 3600 + 1, 3600)[1] == "dead"
    assert classify(-5, 3600) == (0.0, "ok")               # clock skew never goes negative
    with pytest.raises(ValueError):
        classify(10, 0)


def test_estimate_heartbeat_from_history_ignores_deviation_triggered_updates():
    # heartbeat updates every 3600s with ~no price change; plus two big-move updates that must not count
    ups = [(0, 2000.0), (3600, 2000.2), (7200, 2000.1), (7500, 2050.0), (7800, 2100.0), (11400, 2100.1), (15000, 2100.0)]
    assert estimate_heartbeat(ups, deviation_bps=50) == 3600.0
    assert estimate_heartbeat(ups[:3], deviation_bps=50) is None   # too little data to say


def test_gap_stats():
    s = gap_stats([(0, 1.0), (100, 1.0), (400, 1.0)])
    assert s == {"updates": 3.0, "max_gap_s": 300.0, "median_gap_s": 200.0}


# ------------------------------------------------------------------ deviation / depeg / sequencer
def test_deviation_signs_and_classes():
    assert deviation_bps(2010, 2000) == pytest.approx(50.0)
    assert deviation_bps(1990, 2000) == pytest.approx(-50.0)
    assert classify_deviation(40, 50) == "ok" and classify_deviation(-120, 50) == "drift" and classify_deviation(200, 50) == "lag"
    with pytest.raises(ValueError):
        deviation_bps(1, 0)


def test_persistent_breach_needs_coverage_and_every_sample_over_threshold():
    now = 10_000
    steady = [(now - 600 + i * 60, 80.0) for i in range(11)]
    assert persistent_breach(steady, 50, 600, now)
    assert not persistent_breach(steady[5:], 50, 600, now)                       # only covers 5 minutes
    assert not persistent_breach(steady[:5] + [(now - 100, 10.0)] + steady[6:], 50, 600, now)   # one sample inside band
    assert not persistent_breach([], 50, 600, now)


def test_peg_classes_and_masking():
    assert classify_peg(peg_deviation_bps(0.998), 50, 200) == "ok"
    assert classify_peg(peg_deviation_bps(0.99), 50, 200) == "warn"
    assert classify_peg(peg_deviation_bps(0.97), 50, 200) == "depeg"
    assert masking("ok", "depeg") and masking("ok", "warn")
    assert not masking("warn", "depeg") and not masking("ok", "ok")


def test_sequencer_states():
    assert classify_sequencer(1, 1000, 2000)[0] == "down"
    assert classify_sequencer(0, 1000, 2000, grace_s=3600) == ("grace", 1000)
    assert classify_sequencer(0, 1000, 1000 + 3600, grace_s=3600)[0] == "grace"       # boundary is still grace
    assert classify_sequencer(0, 1000, 1000 + 3601, grace_s=3600)[0] == "ok"


# ------------------------------------------------------------------ score
@settings(max_examples=200, deadline=None)
@given(st.floats(0, 50), st.floats(0, 50), st.floats(0, 5000), st.sampled_from(["ok", "warn", "depeg"]), st.booleans(),
       st.sampled_from(["ok", "grace", "down"]))
def test_prop_score_is_bounded_and_staleness_never_improves_it(r1, r2, dev, peg, mask, seq):
    lo, hi = sorted((r1, r2))
    s_lo, _ = health_score(lo, 1.0, 3.0, dev, 50, 3, peg, mask, False, seq)
    s_hi, bd = health_score(hi, 1.0, 3.0, dev, 50, 3, peg, mask, False, seq)
    assert 0 <= s_hi <= s_lo <= 100
    assert all(v > 0 for v in bd.values())


def test_score_breakdown_names_every_penalty():
    s, bd = health_score(2.0, 1.0, 3.0, 400, 50, 3, "depeg", True, False, "ok")
    assert set(bd) == {"staleness", "deviation", "peg", "masking"}
    assert sum(bd.values()) == pytest.approx(125) and s == 0          # penalties add up past 100, the score floors at 0
    s2, bd2 = health_score(2.0, 1.0, 3.0, None, 50, 3, "warn", False, False, "ok")
    assert bd2 == {"staleness": 30.0, "peg": 15.0} and s2 == pytest.approx(55.0)
    assert health_score(0.5, 1.0, 3.0, 10, 50, 3, "ok", False, False, "ok")[0] == 100
    assert health_score(0.5, 1.0, 3.0, 10, 50, 3, "ok", False, True, "ok")[0] == 0


# ------------------------------------------------------------------ references
def test_tick_math_and_twap():
    assert tick_to_price(0, 18, 18) == 1.0
    assert tick_to_price(0, 18, 6) == pytest.approx(1e12)
    tick = math.log(2000) / math.log(1.0001)
    assert tick_to_price(tick, 0, 0) == pytest.approx(2000, rel=1e-9)
    assert twap_tick(1000, 1000 + 1800 * 5, 1800) == 5.0


def test_median_reference():
    assert median_reference([]) is None
    assert median_reference([1.0, 100.0, 1.01]) == 1.01       # one bad source does not move the median


class _H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": {"amount": "2000.5"}, "list": [{"p": 4.0}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def log_message(self, *a):
        pass


def test_http_price_source_dotted_keys_and_invert():
    srv = HTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}/x"
    try:
        assert HttpPriceSource("t", url, key="data.amount").fetch() == 2000.5
        assert HttpPriceSource("t", url, key="list.0.p", invert=True).fetch() == 0.25
        with pytest.raises(KeyError):
            HttpPriceSource("t", url, key="nope").fetch()
    finally:
        srv.shutdown()


# ------------------------------------------------------------------ config
YAML = """
persistence_s: 300
staleness: {late_at: 1.0, stale_at: 2.0, dead_at: 4.0}
feeds:
  - {symbol: "ETH / USD", heartbeat_s: 3600, deviation_bps: 50, refs: [{name: cb, type: http, url: "http://x", key: price}]}
  - {symbol: USDC/USD, heartbeat_s: 86400, deviation_bps: 25, peg: 1.0}
  - {symbol: SEQUENCER, kind: sequencer, grace_s: 1800}
ratios:
  - {name: STETH/ETH, numerator: STETH/USD, denominator: ETH/USD, warn_bps: 100, depeg_bps: 300}
"""


def test_load_config_and_symbol_matching(tmp_path):
    p = tmp_path / "feeds.yaml"; p.write_text(YAML)
    cfg = load_config(p)
    assert cfg.persistence_s == 300 and cfg.staleness.stale_at == 2.0
    assert cfg.spec_for("eth/usd").heartbeat_s == 3600 and cfg.spec_for(" ETH  /  USD ").configured
    unknown = cfg.spec_for("FOO / BAR")
    assert not unknown.configured and unknown.symbol == "FOO/BAR"
    assert normalize_symbol("ETH / USD") == "ETH/USD"
    refs = build_refs(cfg.spec_for("ETH/USD").refs)
    assert refs[0].name == "cb"
    with pytest.raises(ValueError):
        build_refs(load_config(p).ratios[0].refs + [__import__("tahadhari.oracle.config", fromlist=["RefSpec"]).RefSpec("u", "univ3", {})])


# ------------------------------------------------------------------ monitor
def cfg():
    return OracleConfig(feeds=[FeedSpec("ETH/USD", heartbeat_s=3600, deviation_bps=50),
                               FeedSpec("USDC/USD", heartbeat_s=86400, deviation_bps=25, peg=1.0),
                               FeedSpec("STETH/USD", heartbeat_s=3600, deviation_bps=50),
                               FeedSpec("SEQUENCER", kind="sequencer", grace_s=3600)],
                        ratios=[RatioSpec("STETH/ETH", "STETH/USD", "ETH/USD", 1.0, 100, 300)])


def snap(sym, price, updated_at, dec=8, kind="price", started=None):
    return FeedSnapshot(f"0x{abs(hash(sym)) % 10**8:08x}", sym.replace("/", " / "), kind, dec, 1, round(price * 10**dec),
                        started if started is not None else updated_at, updated_at)


def by_symbol(rows):
    return {r.symbol: r for r in rows}


def test_healthy_feeds_score_100_and_have_no_flags():
    rows = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 600), snap("USDC/USD", 1.0, NOW - 3600)], NOW,
                                  {"ETH/USD": 2001.0, "USDC/USD": 1.0}))
    assert rows["ETH/USD"].health == 100 and rows["ETH/USD"].flags == [] and rows["ETH/USD"].state == "ok"
    assert rows["USDC/USD"].health == 100


def test_stale_feed_is_flagged_and_loses_score():
    rows = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 3 * 3600)], NOW))
    r = rows["ETH/USD"]
    assert r.state == "stale" and "stale" in r.flags and r.staleness_ratio == pytest.approx(3.0) and r.health < 60
    assert by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 4 * 3600)], NOW))["ETH/USD"].state == "dead"


def test_oracle_lag_vs_market():
    r = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 100)], NOW, {"ETH/USD": 2400.0}))["ETH/USD"]
    assert "oracle_lag" in r.flags and r.deviation_bps == pytest.approx(-1666.67, rel=1e-3) and r.health < 80
    near = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 100)], NOW, {"ETH/USD": 2005.0}))["ETH/USD"]
    assert near.flags == []                                  # 25 bp is inside the feed's normal band


def test_masked_depeg_is_the_critical_case():
    r = by_symbol(evaluate_all(cfg(), [snap("USDC/USD", 1.0, NOW - 100)], NOW, {"USDC/USD": 0.88}))["USDC/USD"]
    assert {"market_depeg", "masking_depeg", "oracle_lag"} <= set(r.flags)
    assert r.breakdown["masking"] == 40 and r.health <= 45
    followed = by_symbol(evaluate_all(cfg(), [snap("USDC/USD", 0.88, NOW - 100)], NOW, {"USDC/USD": 0.88}))["USDC/USD"]
    assert "depeg" in followed.flags and "masking_depeg" not in followed.flags       # oracle agrees with the market


def test_invalid_answer_zeroes_the_score():
    r = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 0.0, NOW - 10)], NOW))["ETH/USD"]
    assert "invalid_answer" in r.flags and r.health == 0


def test_sequencer_down_propagates_to_every_price_feed():
    seq = snap("SEQUENCER", 1, NOW - 120, dec=0, kind="sequencer", started=NOW - 120)
    rows = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 60), seq], NOW))
    assert rows["SEQUENCER"].state == "down" and "sequencer_down" in rows["ETH/USD"].flags and rows["ETH/USD"].health == 0
    back = snap("SEQUENCER", 0, NOW - 120, dec=0, kind="sequencer", started=NOW - 120)
    rows = by_symbol(evaluate_all(cfg(), [snap("ETH/USD", 2000, NOW - 60), back], NOW))
    assert rows["SEQUENCER"].state == "grace" and "sequencer_grace" in rows["ETH/USD"].flags and rows["ETH/USD"].health <= 50


def test_unconfigured_feed_is_flagged():
    r = by_symbol(evaluate_all(cfg(), [snap("DOGE/USD", 0.1, NOW - 10)], NOW))["DOGE/USD"]
    assert "unconfigured" in r.flags and not r.configured


def test_lst_ratio_from_two_feeds():
    snaps = [snap("STETH/USD", 1960, NOW - 100), snap("ETH/USD", 2000, NOW - 200)]
    rows = by_symbol(evaluate_all(cfg(), snaps, NOW, {"STETH/ETH": 0.93}))
    r = rows["STETH/ETH"]
    assert r.price == pytest.approx(0.98) and r.peg_dev_bps == pytest.approx(-200)
    assert "ratio_warn" in r.flags and "market_ratio_depeg" in r.flags       # oracle only warns, market says depeg
    assert evaluate_ratio(cfg(), cfg().ratios[0], {}, NOW, None) is None      # a missing leg yields no ratio


# ------------------------------------------------------------------ replay
def usdc_spec():
    return FeedSpec("USDC/USD", heartbeat_s=86400, deviation_bps=25, peg=1.0)


def test_replay_masked_depeg_flags_early_and_for_hours():
    rows = replay(cfg(), usdc_spec(), synthetic_usdc_depeg(oracle_follows=False))
    t0 = rows[0].ts
    mask = first_time(rows, "masking_depeg")
    assert mask is not None and 60 <= (mask - t0) / 60 <= 70           # market crosses 50 bp at about 65 minutes
    assert first_time(rows, "market_depeg") > mask                      # warn precedes the 200 bp depeg flag
    assert sum("masking_depeg" in r.flags for r in rows) > 150          # and it persists for hours
    assert first_time(rows, "depeg") is None                            # the oracle itself never reports it


def test_replay_following_oracle_masks_only_briefly():
    rows = replay(cfg(), usdc_spec(), synthetic_usdc_depeg(oracle_follows=True))
    assert first_time(rows, "depeg") is not None
    assert sum("masking_depeg" in r.flags for r in rows) < 30
    assert len(transitions(rows)) < len(rows)
