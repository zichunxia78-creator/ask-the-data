# Errata (added 2026-12-03; original files left unchanged)

1. **"Graded by hand" in `GRADES.md` is inaccurate.** The 48 held-out runs were graded by Claude (the AI assistant that also built the agent), reading each answer against the frozen `pass_if` criteria. **No human has reviewed these grades yet.** Read "43/48" as an AI-graded result, not a human-reviewed one.
2. **The grader is not independent of the builder.** The same assistant wrote the agent, the questions, the answer key and the grades. The answer key's numbers come from plain pandas, independent of the agent's code, but the behaviour judgements are not independent.
3. **After the HITL backend fixes, H11 and H16 are regression cases, not unseen ones.** They guided those fixes, so later results on them do not measure generalisation. The new unseen set is `heldout_v2/`, frozen before the fixes.
