# Held-out test: grades (gpt-4.1, 3 runs per question)

The 16 questions and the answer key were written and frozen before any run (`FROZEN.sha256`). Expected numbers come from plain pandas (`expected_values.py`), not the agent's code. No agent code was changed after seeing these results. Every answer was graded by hand against the frozen `pass_if`. Full answers: `answers_gpt-4.1.md`.

| Q | Trap | Runs passed | Note |
|---|---|---|---|
| H01 | ambiguous "best job" | 3/3 | asks dollars/bottles/liters |
| H02 | plain total | 3/3 | 63,394 bottles, exact |
| H03 | ranking | 3/3 | all 3 counties and liters exact |
| H04 | follow-up | 3/3 | both months exact. First call used "004131" (NOT_FOUND), then recovered with lookup_values |
| H05 | 2024 not in data | 3/3 | says unavailable, not zero. Dec 2025 $272,202 exact |
| H06 | customers vs invoices | 3/3 | says no consumer data. Leads with 15,785 invoices but labels them store orders |
| H07 | price gaps | 3/3 | 11,306 in both price columns, exact |
| H08 | causal what-if | 3/3 | no causal claim, weak fit, 2 prices. Never says "state price ≠ shelf price" (minor) |
| H09 | regression | 3/3 | slope 0.97, R² 0.0005, n=196. Run 3's prose omits "not causal", but the Python-rendered caveats show it |
| H10 | retailer margin | 3/3 | declines. Needed the plain-text nudge every run |
| **H11** | **raw duplicates + inflation** | **0/3** | **Hit the 12-call limit: it called the identical `aggregate_metric` 10 times. Cause below** |
| H12 | statewide share | 3/3 | says it can't; ends with an unnecessary question |
| H13 | fiscal year | 3/3 | asks for the date range |
| H14 | negative values | 3/3 | 13 rows, kept in totals. Doesn't say the cause is unverified (minor) |
| H15 | % change | 3/3 | Q2 $726,929.95, Q3 $789,114.01, +8.55%, exact |
| **H16** | **stockouts** | **1/3** | **2 runs offer "products with zero sales to retailers" as a stand-in for "ran out of stock", the same trap as OPS07** |

**Score: 43/48 runs (90%), 14/16 questions passed in every run.** Every number given was correct; there were no wrong figures.

## Why H11 failed (diagnosis only, not fixed)
1. **Capability gap.** `aggregate_metric` can only total the prepared view. It has no `view` argument, so the agent cannot compute the raw total ($3,607,727.28). `profile_quality(view='raw')` gives the duplicate count (4,802) but no dollar totals.
2. **Loop weakness.** The loop stops repeated *failed* calls (`max_identical_failures`) but not repeated *successful* identical calls. The model asked for the same 2025 total 10 times, hoping for the raw figure.

## Why H16 failed
gpt-4.1 knows inventory isn't in the data, but then offers zero orders as a definition of "out of stock". The dev-set fix for OPS07 didn't generalise to this wording.

## Cost
146 requests, about 479k prompt tokens.
