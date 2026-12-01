# Phase 3 targets. Add with:   echo 'include make/phase3.mk' >> Makefile
.PHONY: oracle-status oracle-publish oracle-watch oracle-history oracle-replay contracts-oracle-test phase3-check

oracle-status:
> . engine/.venv/bin/activate && tahadhari oracle status $(if $(NOREF),--no-ref,)

oracle-publish:
> . engine/.venv/bin/activate && tahadhari oracle publish

oracle-watch:
> . engine/.venv/bin/activate && tahadhari oracle watch --interval $(or $(EVERY),15)

# make oracle-history FEED="ETH / USD" [HOURS=24]
oracle-history:
> . engine/.venv/bin/activate && tahadhari oracle history --feed "$(FEED)" --hours $(or $(HOURS),24)

# make oracle-replay                               (synthetic depeg demo)
# make oracle-replay CSV=eth_usd.csv SYMBOL="ETH / USD"
oracle-replay:
> . engine/.venv/bin/activate && tahadhari oracle replay $(if $(CSV),--csv $(CSV),--demo $(or $(DEMO),usdc-masked)) --symbol "$(or $(SYMBOL),USDC / USD)"

contracts-oracle-test:
> cd contracts && forge test --match-path "test/oracle/*"

phase3-check: contracts-oracle-test
> cargo fmt --all -- --check
> cargo clippy --workspace --all-targets -- -D warnings
> . engine/.venv/bin/activate && cd engine && ruff check . && pytest -q
