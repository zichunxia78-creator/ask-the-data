# Held-out v3 (unseen set)

Written and frozen on 2026-12-03, **before** the v7 fixes (wandering hypothesis, gentler no-progress guard). v2 guided those fixes, so it is now a **regression set**.

- Pre-v7 agent: `comparison/v6/agent`. Fixed agent: `agent/`.
- Do not change agent code based on v3 results; if that happens, v3 becomes a regression set and a v4 is needed.
- Outcomes: PASS / OVER-ASK / FAIL. Label every grade as automatic, AI (Claude) or human.
- Disclosure: the same assistant wrote the fixes, these questions and the answer key (plain pandas, independent of agent code).
