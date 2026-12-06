# Held-out v2 (unseen set)

Written and frozen on 2026-12-03, **before** the HITL backend fixes (context provenance, specific-period check, unverified status, no-progress stop, partial caveats, unsupported-concept rule).

- The pre-fix agent is frozen in `comparison/v5/agent` (hash 5480a6f4aa61beb7). The fixed agent is in `agent/`.
- No paid runs yet. Plan: run both agents on these questions, then grade.
- Do not change agent code based on v2 results. If that happens, v2 becomes a regression set and a v3 set is needed.
- Grading outcomes: PASS / OVER-ASK (asked when it could have answered) / FAIL. Record who graded each result: automatic check, AI (Claude) or human.
- Disclosure: the same assistant wrote the fixes and these questions, so the questions target the fixed behaviours by design. They are not a random sample of user questions.

**Status change (2026-12-03):** v2 results (see GRADES.md) guided the v7 fixes, so v2 is now a **regression set**. The next unseen set is `heldout_v3/`.
