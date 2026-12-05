# Phase 4 targets. Add with:   echo 'include make/phase4.mk' >> Makefile
.PHONY: liq-snapshot liq-status liq-verify liq-runs liq-series liq-publish liq-watch liq-params concentration stress-whales phase4-check

liq-snapshot:
> . engine/.venv/bin/activate && tahadhari liquidity snapshot

liq-status:
> . engine/.venv/bin/activate && tahadhari liquidity status --hours $(or $(HOURS),6)

# golden check: do the interest-rate parameters we read reproduce the protocol's own borrow rate?
liq-verify:
> . engine/.venv/bin/activate && tahadhari liquidity verify

# make liq-runs ASSET=USDC
liq-runs:
> . engine/.venv/bin/activate && tahadhari liquidity runs --asset $(or $(ASSET),USDC)

# make liq-series ASSET=USDC [HOURS=6]
liq-series:
> . engine/.venv/bin/activate && tahadhari liquidity series --asset $(or $(ASSET),USDC) --hours $(or $(HOURS),6)

liq-publish:
> . engine/.venv/bin/activate && tahadhari liquidity publish

liq-watch:
> . engine/.venv/bin/activate && tahadhari liquidity watch --interval $(or $(EVERY),30)

liq-params:
> . engine/.venv/bin/activate && tahadhari liquidity params --hours $(or $(HOURS),24)

concentration:
> . engine/.venv/bin/activate && tahadhari concentration $(if $(REDACT),--redact,)

# make stress-whales ASSET=WETH MOVE=0.5
stress-whales:
> . engine/.venv/bin/activate && tahadhari stress-whales --asset $(or $(ASSET),WETH) --move $(or $(MOVE),0.5)

phase4-check:
> . engine/.venv/bin/activate && cd engine && ruff check . && TEST_DATABASE_URL=$${TEST_DATABASE_URL:-postgres://tahadhari:tahadhari@localhost:5433/tahadhari} pytest -q
