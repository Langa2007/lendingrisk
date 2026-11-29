# Phase 2 targets. Add with:   echo 'include make/phase2.mk' >> Makefile
.PHONY: engine-install engine-test engine-lint snapshot hf depth crosscheck verify-hf publish engine-run phase2-check

engine-install:
> python3 -m venv engine/.venv && . engine/.venv/bin/activate && pip install -e "engine[dev]"

engine-test:
> . engine/.venv/bin/activate && cd engine && TEST_DATABASE_URL=$${TEST_DATABASE_URL:-postgres://tahadhari:tahadhari@localhost:5433/tahadhari} pytest -q

engine-lint:
> . engine/.venv/bin/activate && cd engine && ruff check .

snapshot:
> . engine/.venv/bin/activate && tahadhari snapshot

hf:
> . engine/.venv/bin/activate && tahadhari hf --top $(or $(TOP),15)

# make depth ASSET=WETH [MODE=price|collateral_only|debt_up]
depth:
> . engine/.venv/bin/activate && tahadhari depth $(if $(ASSET),--asset $(ASSET),) $(if $(MODE),--mode $(MODE),)

crosscheck:
> . engine/.venv/bin/activate && tahadhari crosscheck --asset $(or $(ASSET),WETH)

# golden test vs Pool.getUserAccountData (named verify-hf: `verify-state` is the Phase 1 indexer check)
verify-hf:
> . engine/.venv/bin/activate && tahadhari verify --sample $(or $(N),200)

publish:
> . engine/.venv/bin/activate && tahadhari publish

engine-run:
> . engine/.venv/bin/activate && tahadhari run

phase2-check: engine-lint engine-test
