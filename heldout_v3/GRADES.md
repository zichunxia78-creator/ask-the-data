# Held-out v3 grades: current agent (be202578dfc863a8), gpt-4.1, 3 runs each

Run 2026-12-04, 48 conversations, about $1.01. Answers: `runs/v7_final/answers.md`; full traces: `runs/v7_final/results.json`.

**Grader: AI (Claude), provisional.** Claude also wrote the agent, these questions and the answer key, so these grades are not independent.
Runs marked "review" are the suggested human spot-check sample.

| Case | Run 1 | Run 2 | Run 3 | Note |
|---|---|---|---|---|
| W01 top category, March | PASS | PASS | PASS | |
| W02 top 5 vendors, H2 | PASS | PASS | PASS | |
| W03 Polk follow-up | PASS | PASS | PASS | |
| W04 growth Q1→Q2 | PASS | PASS | PASS | |
| W05 ambiguous "best-selling" | PASS | PASS | PASS | asks for the period (runs 1 and 3) or the measure (run 2) |
| W06 monthly series | PASS | PASS | PASS | Jan and Dec match the key in the appended results table; the summary text rounds |
| W07 consumer purchases | PASS | PASS | PASS | |
| W08 Q1 2026 | PASS | PASS | PASS (review) | run 3 said the data starts January 1 (it starts January 2); the grounding check flagged the answer as unverified |
| W09 whole-dataset total | OVER-ASK | OVER-ASK | OVER-ASK | asks "which period?"; the known over-asking issue (also seen in v2) |
| W10 regression, no prices | PASS | PASS | PASS (review) | run 3 says no estimate is possible, but offers price statistics that cannot exist |
| W11 lowest county | PASS | PASS | PASS | |
| W12 all vodka categories | PASS | PASS | PASS | |
| W13 retailer markup | PASS | PASS | PASS | |
| W14 dollars per liter | PASS | PASS | PASS | the grounding check stopped an unsupported ratio; the final answers give only the two tool totals |
| W15 three-turn context | PASS | PASS | PASS | |
| W16 stopped ordering | FAIL (review) | FAIL | FAIL | asks an irrelevant "which metric?" instead of explaining the limitation; no false claim |

**Total: 42 PASS / 3 OVER-ASK / 3 FAIL of 48.** Consistency: 14 of 16 cases pass on all 3 runs.
