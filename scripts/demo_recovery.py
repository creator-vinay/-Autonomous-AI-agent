"""Module 9 LIVE demo: induced failures and real recovery.

Real orchestrator, real recovery policy, REAL web searches (DDGS). 0 Gemini calls.
  Scenario 1: the first search attempt fails on purpose (fault injection, labelled
              "[INDUCED]"); the retry is a real search.
  Scenario 2: a far too long query is rejected by the real search tool; recovery revises
              it to a short query and searches again for real.
  Scenario 3: a nonsense query: retry, then a revised query, then the agent gives up and
              the dependent calculation is skipped instead of guessing.
Real searches can also fail on their own (see README); any such failure is shown as it is.

Run (project root, venv active; takes about 30-60 seconds because of polite waits):
    python scripts/demo_recovery.py
"""

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import agent" when run as a script

from agent.calculator import CalculatorTool  # noqa: E402
from agent.fault_injection import FaultInjectingTool  # noqa: E402
from agent.models import ExecutionPlan, GoalAnalysis, ToolName  # noqa: E402
from agent.orchestrator import Orchestrator  # noqa: E402
from agent.planner import PlanningResult  # noqa: E402
from agent.search_tool import WebSearchTool  # noqa: E402
from agent.trace import ExecutionTrace, render_trace  # noqa: E402

LONG_QUERY = "renewable energy " + "capacity growth statistics worldwide latest report " * 8


def trace_for(goal: str, tasks: list[dict]) -> ExecutionTrace:
    plan = ExecutionPlan.model_validate({"goal": goal, "tasks": tasks})
    analysis = GoalAnalysis(objective=goal, key_topics=["renewable energy"], needs_calculation=False, in_scope=True)
    result = PlanningResult(goal=goal, analysis=analysis, plan=plan, model_version="(hand-written plan)", corrections=0)
    return ExecutionTrace.from_planning(result, listener=lambda e: print(f"  [live] {e.message}"))


def search(task_id: str, query: str) -> dict:
    return {"id": task_id, "description": f"Search: {query[:40]}", "tool": "web_search",
            "tool_input": query, "expected_output": "Search results with URLs"}


def scenario(title: str, goal: str, tasks: list[dict], search_tool) -> None:
    print("\n" + "=" * 78 + f"\n{title}\n" + "=" * 78)
    trace = trace_for(goal, tasks)  # created after the heading, so its first event prints in place
    Orchestrator({ToolName.WEB_SEARCH: search_tool, ToolName.CALCULATOR: CalculatorTool()}).run(trace)
    print()
    print(render_trace(trace, show_timeline=False))


def main() -> None:
    logging.basicConfig(level=logging.WARNING, format="[log] %(levelname)s %(message)s", stream=sys.stdout)
    for noisy in ("primp", "ddgs", "agent.search_tool"):
        logging.getLogger(noisy).setLevel(logging.ERROR)
    print("LIVE RECOVERY DEMO - real DDGS searches, 0 Gemini calls. [INDUCED] = failure injected on purpose.")

    scenario(
        "SCENARIO 1: induced timeout on attempt 1 -> retry_same -> real search",
        "Find recent solar energy capacity data", [search("T1", "solar energy capacity 2025")],
        FaultInjectingTool(WebSearchTool(), [("SearchTimeoutError", "simulated search timeout")]),
    )
    scenario(
        "SCENARIO 2: query too long (real InvalidQueryError) -> revise_input -> real search",
        "Find renewable energy capacity growth statistics", [search("T1", LONG_QUERY)],
        WebSearchTool(),
    )
    scenario(
        "SCENARIO 3: nonsense query -> retry -> revised query -> give up; T2 skipped, nothing guessed",
        "Find data for a nonsense query", [
            search("T1", "xqzvjw kplmnrt zzqqyy vbnmw 9981723"),
            {"id": "T2", "description": "Calculate a percentage from T1's figures", "tool": "calculator",
             "expected_output": "A percentage", "depends_on": ["T1"]},
        ],
        WebSearchTool(),
    )


if __name__ == "__main__":
    main()
