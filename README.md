# Agentic AI Research & Analysis Assistant

An autonomous research agent. You give it a goal in plain language; it **plans** the work with
Gemini, shows the plan, **executes** it step by step with real tools (live web search and a safe
calculator), **recovers** from failures, and writes an **evidence-based report** in which every
figure is quoted from a real source.

Built in Python with the official `google-genai` SDK (Gemini), DDGS web search, Pydantic and
Streamlit. No agent frameworks (no LangChain / CrewAI / AutoGen), no vector database, no paid APIs.

| Assignment objective | How it is met |
|---|---|
| (a) Accept a high-level goal | CLI (`python -m agent.runner "goal"`) and a Streamlit web UI |
| (b) Decompose into steps | Gemini returns a validated plan (Pydantic models, rules R1–R5, dependency checks) that is **shown before any step runs** |
| (c) At least two tools | `web_search` (DDGS, live web) and `calculator` (AST-based, no `eval`), plus an evidence-only analysis step |
| (d) Self-correct | Retry with backoff, revised search queries, corrected LLM output, fallback model, budgets, partial evidence |
| (e) Structured output | Markdown + JSON report: answer, quoted figures, numbered real sources, gaps, execution trace |

## Architecture

![Architecture and control flow](docs/architecture.svg)

(PNG copy: [docs/architecture.png](docs/architecture.png))

Control flow for one goal:

1. **Planner** (`agent/planner.py`) checks the goal (length, scope) without any API call, then asks
   Gemini for a structured `GoalAnalysis` + `ExecutionPlan`. Python validates it (max 8 tasks,
   unique ids, no unknown or circular dependencies, rules R1–R5 below). If it is invalid, Gemini
   gets one correction request listing the exact errors.
2. The **plan is printed / shown before execution** (all tasks `PENDING`).
3. The **orchestrator** (`agent/orchestrator.py`) runs one task per round, in plan order, once its
   dependencies have finished. Before every step it checks the **budget** (time, tool calls,
   Gemini requests, Stop button).
4. A failed attempt goes to the **recovery policy** (`agent/recovery.py`), which decides by error
   type: retry, revise the input, or give up. Every decision is recorded in the trace.
5. The **report builder** (`agent/report.py`) turns the trace into Markdown + JSON **without any
   LLM call**, so the report cannot add claims that the run did not find.

Planner rules (checked in Python, not just asked for in the prompt):
R1 an in-scope goal must have a plan · R2 at least one `web_search` task · R3 search queries must
mention the goal's topics · R4 if the goal needs a calculation there must be a calculator task ·
R5 a calculator task without dependencies may only use numbers stated in the goal; otherwise it
must depend on the tasks that find them.

## Setup

Requirements: Python 3.11+ (tested with 3.14.5), macOS or Linux shell.

```bash
cd agentic-research-assistant
python3.14 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # then put your own Gemini API key in .env
```

Get a free key at <https://aistudio.google.com/apikey>. The key is read only from `.env`, is never
printed, and is removed from every log line, trace and report.

## Run

### Command line

```bash
python -m agent.runner "Compare US solar installations in 2025 with 2024 and calculate the percentage change"
```

The output has three parts: **PLAN (made before execution)**, **EXECUTION (live)** with every tool
call and recovery decision, and **RESULT** (final trace, usage, paths of the log and the report).
A typical run takes 10–30 seconds and 3–5 Gemini requests.

**Demonstrate failure recovery on demand** (the first web search fails on purpose, labelled
`[INDUCED]`, and the agent retries):

```bash
python -m agent.runner --inject-failure "Research and summarize the top 3 developments in renewable energy from the last week"
```

### Web UI

```bash
streamlit run app.py
```

Type a goal and press **Run**. The live box shows the plan and each step as it happens. **Stop**
ends the run after the current step (the remaining tasks are marked skipped, "cancelled by user")
and you still get the report. The sidebar sets the limits for one run and has a demo checkbox
that injects a search failure. Results are shown in tabs (Report, Plan, Execution trace, Live
events) with download buttons for Markdown and JSON. The UI does not save reports on disk.

The agent runs in a background thread (`agent/job.py`), so Streamlit's re-runs never interrupt it.

### Single tools (no Gemini calls)

```bash
python -m agent.search_tool "wind energy capacity growth 2025"
python -m agent.calculator "(43 - 49.99) / 49.99 * 100"
python scripts/demo_recovery.py          # 3 live recovery scenarios, real searches, 0 Gemini calls
```

## Sample runs

Real runs, recorded with `python scripts/record_transcripts.py` (output not edited):

| File | What it shows |
|---|---|
| `docs/transcripts/sample_1_calculation.md` | Plan → two searches (a real empty result, retried) → −14 % computed only from figures quoted in the search results |
| `docs/transcripts/sample_2_induced_failure.md` | `--inject-failure`: an `[INDUCED]` timeout, a retry and a revised query that also found nothing, so T1 **failed**. The summary step still ran on the other search's results and said what was missing. Shows failure reporting and partial evidence, not a successful recovery |
| `docs/transcripts/sample_3_competitive_brief.md` | Appendix A prompt (competitive brief for Zerodha): a failed search recovered by a revised query. The plan had only search steps, so **no written brief** was produced, only the cited evidence (see Limitations) |

Each costs about 3–5 Gemini requests; record one at a time with
`python scripts/record_transcripts.py 2`. More real runs from development, including runs
with real failures (search returned nothing, Gemini 5xx errors, daily quota used up),
are in [docs/transcripts/development/](docs/transcripts/development/).

## How it handles failure

| Problem | What the agent does |
|---|---|
| Search timeout, rate limit, service error | Retry the same query after 2 s, then 4 s (max 3 attempts) |
| Search returns nothing twice / query rejected | Retry with a shorter, simpler query (deterministic, no LLM call) |
| Gemini 5xx or timeout | Retried inside `GeminiClient` (2 s, 4 s) |
| Gemini daily quota used up | Switch to the configured fallback model; logged, never silent |
| Gemini returns an invalid plan or invalid figures | One correction request with the exact validation errors |
| Some dependencies of a task failed | The task runs with the evidence that exists, and says what is missing |
| No dependency completed | The task is skipped (never answered from the model's memory) |
| Numbers for a calculation are not in the evidence | The calculation is skipped with `MissingDataError`: no guessing |
| Time / tool-call / Gemini-request limit, or Stop | The run stops cleanly; remaining tasks are skipped with the reason |
| Too short, too long or out-of-scope goal | Clear message; too short / too long are rejected before any API call |

## Report

The CLI saves every report to `reports/report-<time>-<id>.md` and `.json` (git-ignored):

- **Answer**: each calculated result with its formula and figures. Every figure shows the exact
  quote it came from and a numbered source `[n]`; Python checked that the quote is in a real
  search snippet. Analysis text written by Gemini is labelled as such, and any number or link in
  it that is not in the evidence is flagged with **Check:**.
- **Evidence**: the search results per task (and the revised query, if recovery changed it).
- **Gaps and limitations**: failed and skipped tasks with their full reason, partial evidence,
  the stop reason, an `[INDUCED]` note if a failure was injected, and fixed caveats.
- **How the agent worked** (tasks, attempts, recovery steps), **Sources** (only URLs the search
  really returned) and **Run details** (models, usage).

The JSON file has the same content in structured form (`schema_version` 1).

## Data sources, assumptions and simulated parts

No dataset is used. All facts come from **live web search at run time**.

- **Search**: [DDGS](https://pypi.org/project/ddgs/) with `backend="auto"` (a free metasearch over
  DuckDuckGo and other engines such as Yahoo, Startpage, Mojeek and Wikipedia). In a live test
  the DuckDuckGo-only backend returned HTTP 202 (bot challenge), so "auto" was chosen. Free
  scraping-based search is sometimes empty; this is treated as a possibly temporary error.
- **Evidence = search snippets**: the agent does not download full pages.
- **Gemini free tier**: about 20 requests per day per model was observed for
  `gemini-3.6-flash`; `gemini-3.5-flash-lite` is the fallback. Run limits keep usage small.
- **Simulated / mocked parts are labelled**: unit tests use a fake Gemini SDK and fake tools
  (no network). `scripts/demo_trace.py` and `scripts/demo_orchestrator.py` print `SIMULATED`.
  Fault injection (`--inject-failure`, the UI checkbox, `scripts/demo_recovery.py`) marks every
  injected failure `[INDUCED]`, in the trace and in the report.

## Tests

```bash
pytest -v          # 333 tests, no API key or network needed
```

Unit tests cover every module, including headless tests of the Streamlit UI (`tests/test_app.py`,
Streamlit's `AppTest`) with a fake Gemini client and fake search. Key tests were checked by
breaking the code on purpose (mutation check) to confirm that they fail.

Live tests use the real Gemini API and real web search, so run them sparingly:

```bash
pytest -m integration                      # all live tests
pytest -m integration -k end_to_end -s     # the full agent; checks sources, quotes, limits, no key leak
```

## Configuration (`.env`)

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | (required) | Your Gemini API key |
| `GEMINI_MODEL` | `gemini-3.6-flash` | Main model |
| `GEMINI_FALLBACK_MODELS` | `gemini-3.5-flash-lite` | Used only when the main model's daily quota is used up |
| `SEARCH_BACKEND` | `auto` | DDGS backend |
| `SEARCH_MAX_RESULTS` | `5` | Results per search (1–10) |
| `AGENT_MAX_SECONDS` | `300` | Time limit for one run |
| `AGENT_MAX_TOOL_CALLS` | `20` | Tool-call limit for one run |
| `AGENT_MAX_LLM_REQUESTS` | `15` | Gemini-request limit for one run (planning and retries included) |

Every run also writes a JSON-lines log to `logs/run-<time>-<id>.jsonl` (git-ignored, newest 20 kept).

## Project structure

```
agent/
  config.py            settings from .env (the key is never printed)
  models.py            Pydantic models: Task, ExecutionPlan, ToolResult, RecoveryEvent
  llm_client.py        GeminiClient: retries, fallback model, structured output + correction
  planner.py           goal check, planning prompt, rules R1-R5
  trace.py             execution trace: status machine, events, rendering
  orchestrator.py      runs the plan, calls tools, applies recovery and limits
  search_tool.py       web_search tool (DDGS)
  calculator.py        calculator tool (AST whitelist, no eval)
  calculation_builder.py  figures for a calculation, each verified against a search snippet
  recovery.py          recovery policy
  limits.py            execution budget (time, tool calls, Gemini requests, cancel)
  report.py            Markdown + JSON report (no LLM call)
  logging_setup.py     JSON-lines run logs with secret redaction
  sanitize.py          secret redaction and text shortening
  fault_injection.py   [INDUCED] failures for demonstrations
  runner.py            run_agent(): the single entry point; CLI
  job.py               background run for the UI (progress, Stop)
app.py                 Streamlit UI
scripts/               demos and the transcript recorder
tests/                 unit tests (+ live tests marked "integration")
docs/                  architecture diagram, write-up, transcripts
```

## Limitations

See [docs/WRITEUP.md](docs/WRITEUP.md) for design decisions, limitations and what could be done with
more time. In short: evidence is search snippets only; the plan is made once and not revised
after results arrive; the planner sometimes makes a plan with only search steps, and then there is no
written answer (sample 3; the report and UI say so); units are not checked automatically (e.g. GWdc
vs GW); approximate figures ("nearly 50") may make the agent skip a calculation rather than guess;
a revised search query can lose the year (sample 2); free search is sometimes empty.
