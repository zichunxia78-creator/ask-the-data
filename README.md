# Ask the Data

**A data-analyst agent for people who don't work with data, built so you can see what it understood,
correct it, and check every number.**

Ask a question in plain words, such as "Which stores performed best?". The agent asks what "best"
means if that's unclear, runs the analysis with Python tools over 23k rows of real procurement
records, and answers with a chart drawn directly from the computed result. A panel in the corner
shows how it read your question, where each piece came from, and what it will remember. Click
**change** to correct it.

![Ask view: the panel shows how the agent read the question; the chart comes from the tool result](docs/figures/ask_view.png)

## The idea in 30 seconds

Most failures we found weren't wrong arithmetic. The agent answered a *slightly different question*
than the one asked: bottles instead of dollars, or a guessed period. A final answer can't show
that, so this project makes the agent's understanding visible and correctable.

- **The LLM decides what to ask; Python decides how to compute it and whether it's allowed.** Every
  number comes from a tool. An answer that quotes a figure no tool produced is marked *not verified*.
- **The status panel is built from real tool calls, not from the model's narration.** It shows
  what the agent understood (metric, period, grouping), where each piece came from (*you said*,
  *from your earlier question*, *I chose this*), what it is doing now, and what carries over to
  follow-ups. Design note: [`docs/agent_status_panel.md`](docs/agent_status_panel.md).
- **Memory is committed only by a verified answer**, so an unchecked answer can't quietly become the
  context for the next question.
- **Two views of one system:**
  - **Try the agent** for the person asking;
  - **Review runs** for whoever evaluates the agent: a step-by-step replay of any saved run, with
    the same panel and no API key needed.

## Try it (2 minutes, no API key)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python ui/replay_server.py
```

Open http://127.0.0.1:8765. Under **Review runs**, open any run and step through it with ◀ ▶ (or
the ← → keys) to watch the panel change. Three good places to start:

1. **H04, run 1:** a follow-up question. The metric is tagged *from an earlier question*.
2. Any **Live session:** a vague question, a clarifying question, then a verified answer.
3. **Held-out v2, old vs new agent:** the same frozen questions before and after a fix.

To ask your own questions (uses the OpenAI API):

```bash
cp .env.example .env        # add OPENAI_API_KEY; the key stays on the server, never in the browser
.venv/bin/python ui/replay_server.py
```

Then open **Try the agent**. Tests use a scripted fake model and need no key:
`.venv/bin/python -m pytest -q`.

## How it works

![Agent flow](docs/figures/agent_flow.png)

| Part | Where |
|---|---|
| Our own ReAct loop (native tool calling, no agent framework), step limit, retries, grounding check | `agent/loop.py` |
| 10 tools; every analysis rule enforced in code (coverage, missing values, invoice grain, no causal claims from regression) | `agent/tools.py`, `agent/analytics.py` |
| Checks that the user actually named the metric and period the model claims they did | `agent/provenance.py` |
| Every number in the answer must match a cited result | `agent/grounding.py` |
| Independent rule-based checker for live answers (no LLM; reads the CSV itself) | `ui/verify.py` |
| Status panel, live and replay | `ui/agent_status.py`, `ui/index.html` |
| Design decisions, the options considered, and how each held up | [`docs/design.md`](docs/design.md) |

## Evaluation

- **Three frozen held-out sets** (`heldout/`, `heldout_v2/`, `heldout_v3/`), 16 questions each,
  3 runs per question. Each was frozen (SHA-256) before the agent change it would test. Once a set
  guided a fix, it became a regression set.
- **Every grade names its grader:** automatic script, AI (Claude) or human. AI grades come from the
  same assistant that helped build the agent, so they are *not independent*. They are labelled that
  way and are provisional until a human reviews them. See each folder's `GRADES.md`.
- **Model choice:** gpt-4.1 over gpt-4.1-mini. The score gap was small; the reason was that mini's
  remaining errors were *confidently wrong* (e.g. counting invoice IDs as transactions), the most
  costly failure for this task.
- **A bug found by the checker:** the independent checker showed that a number quoted inside a
  failed tool's error message could "verify" a wrong answer. Fixed, with regression tests that
  fail on the old code (`tests/test_loop.py`).

## How it was built

Built by directing a coding agent (Claude Code). I set the architecture (rules in code, not in the
prompt), the evaluation rules (frozen sets, labelled graders, no paid runs without approval) and
the approval points, and reviewed the results. The coding agent's own grading scripts and
self-checks were wrong more than once. Catching that is why the repository separates *who graded
what* and keeps an independent checker.

## Data

Real public records from the Iowa Alcohol Operations Bureau (Iowa Liquor Sales 2025, CC BY 4.0),
20-store subset. Details and attribution: [`data/README.md`](data/README.md). The data shows
procurement (state sales to retailers), not consumer sales.

This project began as a reference build for a course capstone. Course materials (the supplied
evaluation cases, answer keys and assignment) are not included.
