# Design notes: Ask the Data agent

The plan and alternatives the AI assistant (Claude) proposed before any code was written, what was
chosen, and how each decision held up. Format: the decision record in the course rubric.

> **Public copy.** This repository leaves out course materials (the supplied evaluation cases,
> their answer keys and the original planning document), so a few references below point to
> files that are not included here.
>
> **Authorship.** The options and most of the wording were proposed by the AI assistant. The
> choices, and the corrections marked *(user)*, were made by the project owner. The original
> plan, saved before coding, is `docs/first-session-answer.md` (sections 3–5).

---

## D1. Where the analysis rules live (overall architecture)

- **Options the AI proposed**
  - **A. Open toolbox:** general tools (filter, group, describe, regress) over saved tables, with the rules in the system prompt.
  - **B. Rule-enforcing tools:** domain tools (`aggregate_metric`, `profile_quality`, `fit_price_regression` ...), with every analysis rule enforced in Python inside the tool.
- **How they differ:** where the rules live (prompt vs code); how much freedom the model has
  (chain any steps vs choose a question and its parameters); testability (end to end only vs
  unit tests without an LLM). Comparison table: `first-session-answer.md` §4.
- **Chosen:** B, plus one capped general tool (`describe_metric`) for some exploration.
- **Why:** 11 of the 18 supplied cases are judged on behaviour, and most of them are traps:
  missing prices, duplicates, invoice grain, absent 2024 data. With B, the model decides *what to
  ask* and Python decides *how to compute it and whether it's allowed*. The worst failure for this
  scenario is a confident wrong number, which B prevents in code rather than by instruction.
- **Layer expected to fail most:** layer 2, arguments. The model can pick a valid but wrong option,
  for example bottles when the user meant dollars. Example question: "Which stores performed best?"
- **Rejected:** A. One forgotten rule (Unknown group, coverage check) gives a confident wrong
  number, and correctness can only be tested end to end.
- **Evidence that would change my mind:** many legitimate questions refused as out of scope.
- **Revisited:**
  - 2026-12-03: layer 2 failures appeared as predicted (EVAL08: the model labelled its own guess
    "user"). Fixed in code: Python checks that the user's words name a measure
    (`comparison/COMPARISON.md`, fix 5).
  - Out-of-scope refusals stayed rare.

## D2. Model

- **Options:** gpt-4.1-mini (cheaper) or gpt-4.1.
- **Chosen:** first gpt-4.1-mini; on 2026-12-03 *(user)* changed to **gpt-4.1**. The model name stays configurable.
- **Why:** on the 18-case tuning set × 3 runs, gpt-4.1 v3 scored 52/54 (after manual correction)
  vs mini 49/54. More importantly, mini's remaining failures were the risky kind: a confident wrong
  claim about invoice IDs (EVAL17), and treating zero orders as stockouts (OPS07).
  Evidence: `comparison/COMPARISON.md` §1 and §5.
- **What would change my mind:** mini passing the held-out set with no confident-wrong answers.

## D3. When to ask the user

- **Options:** (a) always ask when the metric or period is missing; (b) assume a default and say so.
- **Chosen:** (a), enforced in Python. A tool returns `NEEDS_CLARIFICATION` when the metric or
  period is missing, or when the model claims the user chose one but the user's words don't say so.
- **Why:** "best stores" or "last quarter" has several valid readings with different answers
  (side-by-side example F: the guessed answer named the wrong store).
- **Cost accepted:** an extra question for phrasings the keyword check doesn't know (e.g. "turnover").
- **Revisited:**
  - 2026-12-03 (v6): user periods are checked against the periods the user actually stated
    (`agent/provenance.py`).
  - v2 results showed over-asking: whole-file questions were asked "which period?". This guided the v7 changes.

## D4. Who holds conversation context

- **Options:** the model (reads earlier turns), or code (a small confirmed frame: metric, period, grouping, scope).
- **Chosen:** code. The frame is committed only by a **verified** answer.
- **Why:** follow-ups ("What about Q2?") then change one field instead of relying on the model to
  remember. An unverified answer can't silently become the context for the next question.
- **Evidence:** side-by-side example J (follow-up still correct after the safeguards).

## D5. How answers are checked

- **Options:** not at all; model self-check; independent check in code.
- **Chosen:** independent check in code (`agent/grounding.py`). Every number in the final answer
  must match a cited Python result. The model gets one revision, then the answer is marked
  **unverified**, not shown as verified.
- **Why:** self-checking by the same model isn't independent; the worst failure is a confident wrong number.
- **Revisited:**
  - 2026-12-03 (v3): invalid citations stopped blocking correct "cannot estimate" answers (fix 6).
  - 2026-12-04: a separate rule-based verifier in the interface (`ui/verify.py`) found a layer-4
    hole. Numbers quoted in a failed tool's error text could "ground" a later answer.
  - Fixed by keeping only an explicit structured `computed` field from failed calls. Regression
    tests in `tests/test_loop.py` fail on the old code and pass on the new.

## D6. Loop control

- **Options:** fully model-driven loop; fixed workflow; model-driven with code guards.
- **Chosen:** model-driven ReAct loop (our own, native tool calling, no framework) with guards:
  - a step limit (raised from 8 to 12 after OPS02);
  - a nudge when the model answers in plain text;
  - a no-progress stop;
  - partial answers that keep their caveats.
- **Revisited:** v7 made the no-progress guard gentler after v2 showed it stopping useful work.

## D7. Order of work *(user)*

- **Chosen:** CLI and back end first, interface later. No paid API runs without approval. Agent
  code changes only with approval.
- **Why:** the evaluation evidence comes from the back end; an interface doesn't change what the agent computes.

---

## Evaluation sets and their status

| Set | Frozen | Status |
|---|---|---|
| `evaluation/` (18 supplied cases) | supplied | tuning set |
| `heldout/` (16) | 2026-12-03 | guided fixes → regression |
| `heldout_v2/` (16) | 2026-12-03, before v6 fixes | guided v7 fixes → regression |
| `heldout_v3/` (16) | 2026-12-03, before v7 fixes | **final unseen set**, run 2026-12-04 on the current agent, 3 runs each |
