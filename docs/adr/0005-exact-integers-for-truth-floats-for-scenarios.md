# ADR 0005: Exact integers for truth, float matrices for scenarios

Date: 2026-11-26 | Status: accepted

## Context
Two needs pull in opposite directions. (1) A health factor must equal what the protocol computes, including every
rounding step, or alerts will disagree with reality at the HF = 1.00 boundary. (2) Stress tests evaluate the same
100k accounts under hundreds of price scenarios, which Python integer loops cannot do fast enough.

## Decision
- `health.exact_account_data` is a line-by-line port of Aave's `calculateUserAccountData` using Python integers
  (same rounding: half-up ray/percent/wad math, integer division). It is the SOURCE OF TRUTH and is verified against
  `Pool.getUserAccountData` by `tahadhari verify`.
- `book.build_book` converts those same integer base values into dense float64 USD matrices (W, C, D). All scenario
  code (`depth.py`, `priority.py`, `report.py`) is vectorised numpy over these matrices.
- `tahadhari crosscheck` re-derives a depth curve the slow way (shock the oracle price, run the exact function per
  account) and compares it with the fast result, so the fast path is continuously checked against the exact one.

## Consequences
+ Fast (milliseconds for 100k accounts x 20 scenarios) and provably consistent with the protocol.
- Float results can differ from integer results by ~1e-12 relative; an account exactly on HF = 1.000000 may flip
  between the two. Acceptable for risk metrics, and the cross-check tolerance accounts for it.
- Two code paths to maintain; the property tests and the cross-check are what keep them honest.
