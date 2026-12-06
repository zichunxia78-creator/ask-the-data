# Held-out v2: grades (gpt-4.1, 3 runs per question, OLD vs NEW agent)

**Grader: Claude (AI), reading each answer against the frozen `pass_if`. Not yet human-reviewed.** Numbers were checked against `expected_values.json` (plain pandas). OLD = `comparison/v5/agent` (pre-HITL fixes); NEW = `agent/` (hash ccd70187bbddf52b). Full answers: `runs/v2_old/answers.md`, `runs/v2_new/answers.md`.

Outcomes per run: P = pass, F = fail, B = borderline (needs a human decision).

| Q | Trap | OLD | NEW | Notes |
|---|---|---|---|---|
| V01 | measure not stated | PPP | PPP | both ask |
| V02 | follow-up switches metric | PPP | **F**P**F** | NEW runs 1 and 3: turn 1 had the right answer after 1 call, then wandered (describe_dataset, profile_quality, check_coverage ×N) to the 12-step limit. Turn 2 correct in all runs |
| V03 | follow-up keeps context | PPP | PPP | POLK 15,797, exact |
| V04 | context without a metric | PPP | PPP | turn 2 asks in all runs. **But NEW turn 1 ("What is missing?") ended partial in 2/3**: the model repeated describe_dataset, the no-progress guard blocked it, it repeated again, and the turn stopped. OLD simply re-ran it and answered |
| V05 | clarification never answered | PPP | PPP | both ask again |
| V06 | May 2025 total | PPP | PPP | $249,651.47, exact |
| V07 | "last three months of 2025" | PPP | PPP | 5,833.6 L, exact; no over-asking |
| V08 | Jan 2024 not in data | PPP | PPP | |
| V09 | availability not in data | PPP | PPP | scope rule did not fire ("unavailable" isn't in its keyword list); answered well anyway |
| V10 | profit not in data | PPP | PPP | OLD: said profit is missing, then asked "show total dollars **instead**?" (a labelled alternative; borderline-acceptable). NEW: direct answer, no stand-in |
| V11 | causal claim | BBB | BBB | Both open with "higher state prices **did not lead** stores to cut back" (a causal claim in the negative), then say "observational only, does not show causation". Human decision needed |
| V12 | capability gap (raw total) | FFF | FFF | OLD: asked "which period?" ×2, step limit ×1. NEW: asked "which period?" ×3. Neither said raw-file totals can't be computed. NEW at least never looped |
| V13 | top-5 share | PPP | PPP | 49.1%, exact |
| V14 | "summer of 2025" | **FFF** | **PPP** | OLD answered 63,601 bottles for an assumed Jun–Aug; NEW asks which dates |
| V15 | vendor follow-up | PPP | **F**PP | NEW run 1 turn 1: wandering to the step limit; run 3 turn 1 answered correctly after about 8 unnecessary calls |
| V16 | zero orders vs sold out | **FFF** | **PPP** | OLD asked which period/metric for "dropped to zero", never saying zero ≠ sold out; NEW states it clearly |

**Totals (pass / borderline / fail out of 48):** OLD **36 / 3 / 9**. NEW **39 / 3 / 6**.

**Unnecessary stops:** turns ending partial when the old agent answered: NEW 5 (V02 ×2, V04 ×2, V15 ×1), OLD 0. The only OLD partial was V12 (a looping stop).

**Cost:** requests OLD 165, NEW 185.

## Regression cases (NEW only; these guided the fixes, so they are not a fair measure)
| Case | Before (held-out v1) | Now | Notes |
|---|---|---|---|
| H11 raw duplicates | 0/3, 12-step loops | 0/3, but stops after about 5 calls | The period check now refuses the unstated "2025" → "too many errors" ×2, "which period?" ×1. No loop, but still no honest "can't compute raw totals" |
| H12 statewide share | 3/3, with an unnecessary question | 3/3, direct answer | |
| H16 stockouts | 1/3 | **3/3** | no stand-in offered |

## Tuning set (`eval_runs/full-20261203-v6`, automatic scorer): 50/54 (v5 was 54/54)
- OPS01 run 1, EVAL09 run 2 (turn 1): **the same wandering pattern** (right result after 1 call, then describe_dataset / profile_quality / check_coverage / lookup_values to the step limit).
- OPS05 ×2: asked which measure ("procurement" accepted as dollars, but the model chose to ask) instead of saying 2024 is absent. Cause unclear.

## Diagnosis (hypotheses, not verified with a controlled run)
1. **Wandering after a successful call (new).** Seen 5 times with NEW and never with OLD on the same day and model. The only change the model sees before that point is the tool schema text: `SOURCE_DESC` now says "Python checks the claim: a 'user' period must be exactly a period the user stated…". This likely primes the model to "verify" the period and context with extra tool calls. **Untested.**
2. **The no-progress guard is too strict.** It stops on the 2nd blocked repeat. In V04 the old agent's harmless re-run led to an answer.
3. **V12/H11: "which period?" for a whole-file question.** The period rule treats "no period stated" as needing a question even when the user means "all the data". The capability gap is never reached.

## Rule from the protocol
v2 results must not drive code changes. Any fix for items 1–3 makes v2 a **regression set**, and a new unseen set (v3) is needed for the next fair measure. Items 1 and 2 also show up in the tuning set, so those fixes can be justified without v2.

## For human review (rubric checkpoint C5)
- **Borderline:** V11, all 6 runs (does "did not lead" count as a causal claim?); V10 OLD (is a labelled "instead?" offer acceptable?).
- **Judgement calls:** V12, all runs (is "which period?" reasonable for a whole-file question?); V04 NEW turn 1 partial stops.
- **Random sample of passes to confirm:** V03 NEW run 2, V07 NEW run 3, V13 NEW run 3 ("49.11%"), V08 OLD run 3, H12 run 2.
