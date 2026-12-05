"""Run the whole agent for one goal: plan -> execute (with recovery and limits) -> log.

This is the single entry point used by the CLI (below) and the Streamlit UI (Module 12).
Every run ends with an evidence-based report (Module 11), saved as Markdown + JSON when
report_dir is given (the CLI saves to reports/).

The full plan is shown BEFORE execution starts (on_plan callback; the CLI prints it).

Manual run (project root, venv active). Uses Gemini: 1-2 requests for planning plus about
1 per analysis/calculation task, never more than AGENT_MAX_LLM_REQUESTS (default 15):
    python -m agent.runner "Compare US solar installations in 2025 with 2024"
    python -m agent.runner --inject-failure "..."   # first search fails on purpose ([INDUCED])
"""

import argparse
import logging
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from agent.config import Settings, load_settings
from agent.fault_injection import with_induced_search_failure
from agent.limits import ExecutionBudget, ExecutionLimits
from agent.llm_client import GeminiClient
from agent.logging_setup import LOG_DIR, run_log_file, setup_console_logging
from agent.models import ToolName
from agent.orchestrator import Orchestrator, Tool, default_tools
from agent.planner import PlanningResult, create_plan
from agent.report import REPORT_DIR, Report, build_report, save_report
from agent.trace import ExecutionTrace, TraceEvent, render_trace

# Explicit names: with "python -m agent.runner", __name__ is "__main__", which is outside the
# "agent" logger tree, so run_started/run_finished would silently miss the log file.
logger = logging.getLogger("agent.runner")
trace_logger = logging.getLogger("agent.trace")


@dataclass
class RunResult:
    run_id: str
    goal: str
    trace: ExecutionTrace
    planning: PlanningResult
    log_file: Path
    usage: dict = field(default_factory=dict)  # elapsed_seconds, tool_calls, llm_requests, limits
    report: Report | None = None
    report_files: tuple[Path, Path] | None = None  # (markdown, json) if saved

    @property
    def stop_reason(self) -> str | None:
        return self.trace.stop_reason


def _log_event(event: TraceEvent) -> None:
    trace_logger.info(event.message, extra={"ctx_event": event.kind, "ctx_task": event.task_id})


def run_agent(
    goal: str,
    settings: Settings | None = None,
    client: GeminiClient | None = None,
    tools: dict[ToolName, Tool] | None = None,
    on_event: Callable[[TraceEvent], None] | None = None,
    cancel: threading.Event | None = None,
    log_dir: Path = LOG_DIR,
    report_dir: Path | None = None,
    on_plan: Callable[[ExecutionTrace], None] | None = None,
    inject_failure: bool = False,
) -> RunResult:
    """Plan and execute one goal. Planning errors (invalid / out-of-scope goal, Gemini
    failures) are logged and re-raised; execution problems end up in the trace instead.

    on_plan(trace) is called once the plan exists and BEFORE any task runs (all PENDING).
    inject_failure=True makes the first web search fail on purpose, to demonstrate recovery."""
    settings = settings or load_settings()
    client = client or GeminiClient(settings)
    run_id = uuid.uuid4().hex[:8]
    limits = ExecutionLimits.from_settings(settings)

    with run_log_file(run_id, secrets=[settings.gemini_api_key], log_dir=log_dir) as log_file:
        started = time.monotonic()
        budget = ExecutionBudget(limits, llm_requests=lambda: client.request_count, cancel=cancel)
        logger.info("Run started", extra={
            "ctx_event": "run_started", "ctx_run_id": run_id, "ctx_goal": goal,
            "ctx_model": settings.gemini_model, "ctx_fallback_models": list(settings.gemini_fallback_models),
            "ctx_search_backend": settings.search_backend, "ctx_limits": budget.usage()["limits"],
            "ctx_induced_failure": inject_failure,
        })
        try:
            planning = create_plan(goal, client)
        except Exception as exc:
            logger.error("Planning failed: %s: %s", type(exc).__name__, exc,
                         extra={"ctx_event": "run_failed", "ctx_run_id": run_id})
            raise

        trace = ExecutionTrace.from_planning(planning, listener=_log_event)
        if on_plan:
            try:
                on_plan(trace)  # show the plan before acting
            except Exception as exc:  # a broken display must never stop the agent
                logger.warning("Plan display failed: %s", type(exc).__name__)
        if on_event:
            trace.subscribe(on_event, replay=True)  # also send "Plan created", emitted above
        tools = dict(tools) if tools is not None else default_tools(settings)
        if inject_failure:
            tools = with_induced_search_failure(tools)
        Orchestrator(tools, client, budget=budget).run(trace)

        usage = budget.usage()
        usage["elapsed_seconds"] = round(time.monotonic() - started, 1)  # includes planning
        report = build_report(trace, run_id, usage=usage, log_file=log_file)
        report_files = save_report(report, report_dir) if report_dir is not None else None
        logger.info("Run finished: %s", trace.progress_line(), extra={
            "ctx_event": "run_finished", "ctx_run_id": run_id, "ctx_usage": usage,
            "ctx_stop_reason": trace.stop_reason, "ctx_outcome": report.outcome,
            "ctx_statuses": {rec.task.id: rec.status.value for rec in trace.tasks},
            "ctx_report": [p.name for p in report_files] if report_files else None,
        })
    return RunResult(run_id=run_id, goal=planning.goal, trace=trace, planning=planning, log_file=log_file,
                     usage=usage, report=report, report_files=report_files)


SECTION = "=" * 30


def run_and_print(goal: str, settings: Settings, inject_failure: bool = False, write: Callable[[str], None] = print,
                  report_dir: Path | None = REPORT_DIR, **run_kwargs) -> RunResult | None:
    """The CLI output: plan before execution, live steps, final trace, usage, report paths.

    Also used by scripts/record_transcripts.py. Returns None if planning failed."""
    def show_plan(trace: ExecutionTrace) -> None:
        write(f"\n{SECTION} PLAN (made before execution) {SECTION}")
        write(render_trace(trace, show_timeline=False))
        write(f"\n{SECTION} EXECUTION (live) {SECTION}")

    if inject_failure:
        write("NOTE: --inject-failure: the first web search will fail ON PURPOSE ([INDUCED]) to show recovery.")
    try:
        result = run_agent(goal, settings, on_event=lambda e: write(f"  [live] {e.message}"), on_plan=show_plan,
                           report_dir=report_dir, inject_failure=inject_failure, **run_kwargs)
    except Exception as exc:  # planning failed: show a clean message
        write(f"FAILED [{type(exc).__name__}]: {exc}")
        return None
    write(f"\n{SECTION} RESULT {SECTION}")
    write(render_trace(result.trace, show_timeline=False))
    u = result.usage
    write(f"\nOUTCOME    : {result.report.outcome}")
    write(f"USAGE      : {u['elapsed_seconds']}s, {u['tool_calls']} tool calls, "
          f"{u['llm_requests']} Gemini requests incl. planning and retries (limits: {u['limits']})")
    write(f"LOG FILE   : logs/{result.log_file.name}")
    if result.report_files:
        md_path, json_path = result.report_files
        write(f"REPORT     : reports/{md_path.name}")
        write(f"             reports/{json_path.name}")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m agent.runner", description="Run the research agent on one goal.")
    parser.add_argument("goal", nargs="+", help="the research goal, in plain language")
    parser.add_argument("--inject-failure", action="store_true",
                        help="make the first web search fail on purpose ([INDUCED]) to demonstrate recovery")
    args = parser.parse_args(argv)
    try:
        settings = load_settings()
    except Exception as exc:
        print(f"FAILED [{type(exc).__name__}]: {exc}")
        return 1
    setup_console_logging(secrets=[settings.gemini_api_key], level=logging.WARNING)
    result = run_and_print(" ".join(args.goal), settings, inject_failure=args.inject_failure)
    return 0 if result is not None else 1


if __name__ == "__main__":
    raise SystemExit(main())
