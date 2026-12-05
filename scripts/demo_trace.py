"""Module 5 demo: how the execution trace looks while tasks run.

SIMULATED: no real tools exist yet (web search = Module 7, calculator = Module 8) and
the orchestrator is Module 6. This script plays the orchestrator's role by hand with
fake tool results, so you can see every status, a retry and a skip. 0 API calls.
No search results, URLs or numbers are produced: simulated outputs are labelled as such.

Run (project root, venv active):
    python scripts/demo_trace.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import agent" when run as a script

from agent.models import (  # noqa: E402
    ExecutionPlan, GoalAnalysis, RecoveryAction, RecoveryEvent, ToolName, ToolResult,
)
from agent.planner import PlanningResult  # noqa: E402
from agent.trace import ExecutionTrace, render_trace  # noqa: E402

GOAL = "Compare solar and wind energy growth in 2025 and calculate the percentage difference"

# The plan Gemini produced for this goal in a real Module 4 run (copied, not generated here).
PLAN = ExecutionPlan.model_validate({
    "goal": GOAL,
    "tasks": [
        {"id": "T1", "description": "Search for statistics on solar energy growth capacity in 2025.",
         "tool": "web_search", "tool_input": "solar energy growth capacity 2025 statistics",
         "expected_output": "Data or figures representing solar energy capacity or growth in 2025."},
        {"id": "T2", "description": "Search for statistics on wind energy growth capacity in 2025.",
         "tool": "web_search", "tool_input": "wind energy growth capacity 2025 statistics",
         "expected_output": "Data or figures representing wind energy capacity or growth in 2025."},
        {"id": "T3", "description": "Calculate the percentage difference between solar and wind energy growth.",
         "tool": "calculator", "depends_on": ["T1", "T2"],
         "expected_output": "The percentage difference value calculated from the 2025 solar and wind data."},
    ],
})


def fake_search(query: str, ok: bool, seconds: float) -> ToolResult:
    if ok:
        return ToolResult(tool=ToolName.WEB_SEARCH, tool_input=query, success=True,
                          output="[simulated - no real search]", duration_seconds=seconds)
    return ToolResult(tool=ToolName.WEB_SEARCH, tool_input=query, success=False,
                      error_type="SearchTimeoutError", error_message="simulated timeout after 10s",
                      duration_seconds=seconds)


def main() -> None:
    print("=" * 78)
    print("SIMULATED EXECUTION - fake tool results, 0 API calls (real tools: Modules 6-8)")
    print("=" * 78)

    result = PlanningResult(
        goal=GOAL,
        analysis=GoalAnalysis(objective="Compare solar and wind energy growth in 2025 and calculate the difference.",
                              key_topics=["solar energy growth 2025", "wind energy growth 2025"],
                              needs_calculation=True, in_scope=True),
        plan=PLAN, model_version="gemini-3.5-flash-lite (copied plan)", corrections=0,
    )
    trace = ExecutionTrace.from_planning(result, listener=lambda e: print(f"  [live] {e.message}"))

    print("\n--- BEFORE EXECUTION ---\n")
    print(render_trace(trace, show_timeline=False))
    print("\n--- LIVE EVENTS (what the UI will receive) ---")

    # T1: works first time.
    trace.start("T1")
    trace.add_tool_result("T1", fake_search(PLAN.tasks[0].tool_input, ok=True, seconds=1.4))
    trace.complete("T1", "SIMULATED: search returned results")

    # T2: times out, retried with the same query, then works.
    trace.start("T2")
    trace.add_tool_result("T2", fake_search(PLAN.tasks[1].tool_input, ok=False, seconds=10.0))
    trace.recover("T2", RecoveryEvent(task_id="T2", attempt=1, error_type="SearchTimeoutError",
                                      error_message="simulated timeout after 10s",
                                      action=RecoveryAction.RETRY_SAME, action_detail="same query, after 2s"))
    trace.start("T2")
    trace.add_tool_result("T2", fake_search(PLAN.tasks[1].tool_input, ok=True, seconds=1.9))
    trace.complete("T2", "SIMULATED: search returned results")

    # T3: no reliable figures were found, so the calculation is skipped instead of guessing.
    trace.start("T3")
    trace.recover("T3", RecoveryEvent(task_id="T3", attempt=1, error_type="MissingDataError",
                                      error_message="simulated: no comparable figures in T1/T2 results",
                                      action=RecoveryAction.SKIP_TASK,
                                      action_detail="never invent numbers; report the gap instead"))

    print("\n--- AFTER EXECUTION ---\n")
    print(render_trace(trace))


if __name__ == "__main__":
    main()
