# Write-up: Agentic AI Research & Analysis Assistant

**Domain.** Research questions on public topics, optionally with a numeric comparison ("Compare US
solar installations in 2025 with 2024 and calculate the percentage change"). This needs live tools,
and every answer can be checked against its sources.

## Design decisions

1. **No agent framework.** A small, explicit loop (plan → execute → report) in plain Python keeps
   every step visible and unit-testable. Gemini is called through the official `google-genai` SDK.
2. **The LLM proposes, code decides.** The plan is a Pydantic schema. Python enforces its structure
   (max 8 tasks, no unknown or circular dependencies) and rules R1–R5 (e.g. at least one web search,
   no invented numbers). Invalid output gets one correction request listing the exact errors; in a
   live run this caught a plan with no search at all. The plan is shown before anything runs.
3. **Numbers are quoted, never generated.** Gemini picks the figures and an exact quote for each.
   Python checks that the quote is in a real search snippet and that the value appears in it. The
   formula uses figure names only, and an AST calculator (no `eval`) computes the result. If the
   figures are missing, the step is skipped and the report says why.
4. **Recovery depends on the error type.** Temporary errors are retried with backoff; empty searches
   get a simpler query. A used-up Gemini quota switches to a fallback model, and this is logged.
   Missing data is not retried. Each task has at most 3 attempts, and each run has time, tool-call
   and Gemini-request budgets plus Stop. `--inject-failure` causes a failure labelled `[INDUCED]`.
5. **Partial evidence is used.** A live run showed one flaky search making a calculation skip although
   the other search held the data. Now a task runs if any dependency completed, and states what is missing.
6. **The report has no LLM call.** It is built from the trace: numbered real sources, exact quotes,
   gaps and caveats. Gemini's analysis text is labelled, and its numbers and links are checked
   against the evidence.
7. **Observability and safety.** A trace state machine records every attempt, with one JSON log per
   run. The API key is redacted everywhere, and web text is escaped. The UI runs the agent in a thread.
8. **Testing.** 333 offline tests (fake Gemini and fake tools, Streamlit `AppTest`), live integration
   tests, and mutation checks on key tests.

## Limitations

- Evidence is search **snippets**, not full pages. "Nearly 50 GW" once made a calculation skip.
- The plan is made **once**; a missing figure is reported, not searched for again.
- **Units are not compared** automatically (a live run compared GWdc with GW; the quotes show it).
- Free DDGS search is sometimes empty, and the Gemini free tier allows about 20 requests per model
  per day. The fallback model is weaker.
- The check on Gemini's analysis is a heuristic warning. The planner may reinterpret a typo
  ("SSC SCL" became "SSC CGL"); this is visible only in the report's Objective line.
- Stop takes effect after the current step.

## With more time

- **Bounded re-planning:** follow-up searches for the figures that are missing.
- **Read the top pages**, not just snippets, and **check units** before calculating.
- **An evaluation set** of 20–30 goals with automatic checks (quotes found, links real, run
  finished), to measure every prompt or policy change.
- A **clarifying question** for ambiguous goals, parallel independent searches, and an official
  search API for reliability.
