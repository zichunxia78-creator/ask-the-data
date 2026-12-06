# Agent status panel: design note

A small translucent panel in the top-right corner of the interface. It shows what the agent
understood from your question, what it is doing, how far along it is, and what it will remember.
It works while the agent is running (**Try the agent**) and when you step through a saved run
(**Review runs**), where no model is called.

![Live, mid-turn](figures/panel_running.png)

---

## 1. Context

Ask the Data is a tool-using agent. A question such as "Which stores performed best?" becomes a
sequence of steps:

1. The model picks a tool and its arguments: metric, period, grouping and filters.
2. Python computes the result.
3. The model writes an answer.
4. Code checks every number in the answer against the results.
5. Only a verified answer is saved as context for follow-up questions.

Before this panel, a user saw only two things:

- **during a turn**, a spinner saying "Agent is working... 14s";
- **after a turn**, the answer, plus a technical trace that most people never open.

The agent's most important decisions were invisible. Which metric did it assume? Was "2025"
something I said, or something it guessed? Will "what about Q2?" reuse the right context? The
most common failure in our evaluation was at exactly this point (layer 2, arguments). The tool ran
correctly and the arithmetic was right, but the agent answered a slightly different question.

## 2. Why we need it

| Problem | What users did before | What the panel changes |
|---|---|---|
| A wrong interpretation looks like a correct answer | Trusted the answer, or opened the raw trace | The interpretation is shown as plain fields (Metric: dollars, Period: 2025) before and during the answer |
| You can't tell what you said from what the agent guessed | No way to tell | Every field carries a source tag: **you said**, **from an earlier question**, **assumed**, **agent's reading** |
| Follow-up questions depend on hidden memory | Hoped the agent remembered | "Will remember for follow-ups" shows exactly what carries over, and says when nothing was saved because the answer wasn't verified |
| A spinner says nothing | Waited, or gave up | "Step 3 of 12 · Totalling dollars by store for 2025" |
| The headline can sound more certain than the evidence | Read "Answered" as "correct" | When the independent checker finds a problem, the headline says so and the dot turns amber |
| Reviewing a saved run means reading JSON | Opened the trace | Step through the run with ◀ ▶ and watch the panel change |

The underlying claim: **people can only correct an agent if they can see what it understood.**
Showing the final answer is not enough, because most failures happen earlier.

## 3. Two audiences, one system

The product is an **interactive interface for asking questions** plus an **evaluation view for
checking the agent's output**. They are two views of the same system, not two tools.

| | Ask (**Try the agent**) | Inspect (**Review runs**, Inspection Kit) |
|---|---|---|
| Who | A person who doesn't work with data | Developers, students, reviewers |
| When | Every day, asking questions | During evaluation, or when an answer looks wrong |
| The answer | A table or bar chart drawn from the tool's own result, plus one or two sentences | Raw results, result IDs, every tool call and argument |
| The panel | "I understood your question as…" in plain words, each item with **change** | Step-by-step replay with source tags and check counts |
| Trust | One line: "Every number matches a calculation on the data", or the name of the check that flagged a problem | All checks, with their method and grader |
| The link | "Details for reviewers" under each answer | "Open in Review runs" jumps to the full replay |

In the Ask view, the technical material (tool steps, raw results, independent checks, "Not
graded") is folded under **Details for reviewers**. It is still there, one click away.

![Ask view: plain panel, bar chart from the tool result, honest trust line](figures/ask_view.png)

### Wording rules for the Ask view

- Field names in everyday words: *Looking at*, *Time period*, *Compared by*, *Only including*.
- Source tags in the first person: *you said*, *from your earlier question*, *I chose this*,
  *my guess*. Anything the agent chose is amber, with a note inviting correction.
- **change** offers a short list (metric, period, grouping) and sends an ordinary message such as
  "Use bottles instead." The correction goes through the same loop and checks as any question and
  is then recorded as *you said*. The panel never changes the agent's state directly.
- Clarifying questions show their options as buttons, so a non-expert can answer with one click.
- The trust line names what was flagged. If the independent check fails on wording (for example,
  "procurement" not explained), it doesn't say "numbers not confirmed".

## 4. Who uses it

| User | Situation | What they need from the panel |
|---|---|---|
| Analyst asking a question | Live, waiting for an answer | "Did it understand me?" and "Is it stuck?" at a glance |
| Student or reviewer evaluating the agent | Replaying test runs | Where in the run the interpretation went wrong |
| Someone seeing the project for the first time (instructor, hiring reviewer) | No API key; opens a saved run | The idea in under a minute, with no setup |

## 5. Design: six questions any agent should answer

The panel is organised around six questions. They apply to any tool-using agent; only the field
names change from one scenario to another.

| # | User's question | Panel section | Ask the Data | Flight rebooking (same pattern) |
|---|---|---|---|---|
| 1 | What does it think I want? | What it understands you asked | metric, period, grouping, filters | dates, budget, baggage, preferences |
| 2 | Where did each piece come from? | Source tag on every field | you said / earlier question / assumed / agent's reading | same |
| 3 | What is it doing right now? | Doing now | "Comparing dollars: Q1 vs Q2" | "Searching flights LHR→JFK on 12 May" |
| 4 | How far along is it? | Headline + progress bar | step n of 12 | same |
| 5 | What will it remember? | Will remember for follow-ups | confirmed context | confirmed itinerary constraints |
| 6 | Can I trust it, and does it need me? | Headline, independent check, "Needs you" | verified / NOT verified / waiting for you | plus: "waiting for your approval to change the booking" |

### Design principles

1. **Built from events, not narration.** Every line comes from a real tool call, its arguments or
   its result. The panel never shows the model describing itself ("Thinking...", "Analysing your
   data..."). A model can say it is checking something it isn't; a recorded tool call can't.
2. **Show where each piece came from.** A value the user stated and a value the agent filled in
   look identical in an answer. The tag makes the difference visible. "Assumed" is highlighted in
   amber because it is where errors start.
3. **Never more confident than the evidence.** The headline follows the weakest signal. If the
   agent's own check passed but the independent checker failed, the headline reports the failure.
4. **Memory is explicit.** What carries into the next question is listed, along with the turn that
   saved it. If nothing was saved, the panel says why.
5. **Same panel live and in replay.** One component and one wording, so what you learn while
   reviewing a run transfers to using the agent, and the reverse.

## 6. Making it easy to use

| Decision | Why |
|---|---|
| Fixed in the top-right corner, about 320 px wide, translucent | Always visible without covering the answer; the page reserves space so content isn't hidden underneath |
| Headline first: coloured dot + one phrase | Answers "Is it OK?" in one glance; the detail is below for those who want it |
| Plain language, no tool names | "Checking whether 2025 is in the data", not `check_coverage(period=2025)`. Tool names stay in the technical details under each answer |
| Fixed section order: Doing → Understands → Steps → Remembers → Check | Answers the questions people ask, in the order they ask them |
| Collapsible: click the header | Experienced users can keep only the headline |
| Updates on its own while running (about every 0.6 s) | Nothing to refresh, and the terminal never needs reopening |
| Replay: ◀ ▶ buttons and the ← → keys, "Turn 2 of 2 · step 3 of 3" | Lets a reviewer find the exact step where the interpretation went wrong |
| Labelled **Live** or **Replay** | Nobody mistakes an old run for the current conversation |
| Footer: "Shown from the tools the agent actually called" | States what the panel is based on, so users know how far to trust it |
| `aria-live="polite"` | Screen readers announce changes without interrupting |

### What it deliberately doesn't do

- **No streaming of the model's text.** It would bring back the narration the panel avoids.
- **No "confidence %".** The agent has no calibrated confidence, and a number would suggest one.
- **No numbers from results.** The panel describes the request; the answer and its cited results
  carry the numbers. This keeps one source of truth for every figure.

## 7. How it works

- `ui/agent_status.py`
  - **Live:** wraps the LLM client and the tool registry of each conversation from the outside, so
    the agent code is unchanged. Records each chosen tool call and each result.
  - **Replay:** `replay_panel()` rebuilds the same snapshots from a saved run record, one per step.
- `ui/live.py`: `LiveManager.state(id)` combines the snapshot with the confirmed context, the turn
  outcome and the independent check.
- `ui/replay_server.py`:
  - `GET /api/live/state?id=` for live mode;
  - `GET /api/run` now includes `panel` for replay.
- `ui/index.html`: the panel (plain version in Ask, technical version in replay), the answer
  tables and bars, and the **change** menus. It polls while a turn runs.
- `result_view()` in `ui/agent_status.py` turns a tool result into a table or bar chart. The
  figures are copied from the result, never from the model's text.
- Tests in `tests/test_live_ui.py`:
  - provenance tags and memory;
  - the running state during a turn;
  - unknown conversations and key leakage;
  - replay frames rebuilt from a saved run.

**Limits**

- "Agent's reading" covers grouping and filters because the tools don't record a source for them.
  Adding a `*_source` argument would need an agent change.
- Older run records (tuning set, held-out v1) didn't save the context, so their memory section
  reads "Not recorded in this run".
- Repeated identical calls are served from the loop's cache, so they appear as "Reused result R1"
  rather than as a new computation.

## 8. Next steps

1. ~~Correct the understanding~~: done (see section 3).
2. **Filters are read-only.** "Only including" has no **change** yet, because filter values (store,
   county, item) need a search box rather than a short list.
3. **A small study** (3–5 people), before and after:
   - Can people tell a verified answer from an unverified one?
   - How quickly do they find a misread metric, with and without the panel?

   The results are the evidence that the panel helps, not just that it exists.

![Replay, follow-up turn: metric carried "from an earlier question"](figures/panel_replay.png)
