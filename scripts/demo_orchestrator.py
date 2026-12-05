"""Module 6 demo: the REAL orchestrator running with SIMULATED tools.

The scheduling, data passing, skipping and trace updates are the real Module 6 code.
Only the tools and the LLM answer are fake (real web search = Module 7, calculator =
Module 8), so this costs 0 API calls. Fake outputs are labelled; no real URLs or numbers.

Run (project root, venv active):
    python scripts/demo_orchestrator.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import agent" when run as a script

from agent.llm_client import LLMResponse  # noqa: E402
from agent.models import ExecutionPlan, GoalAnalysis, ToolName, ToolResult  # noqa: E402
from agent.orchestrator import Orchestrator  # noqa: E402
from agent.planner import PlanningResult  # noqa: E402
from agent.trace import ExecutionTrace, render_trace  # noqa: E402

GOAL = "Compare solar and wind energy growth in 2025 and summarise the key differences"


class SimulatedSearch:
    name = ToolName.WEB_SEARCH

    def __init__(self, outage_for: str | None = None):
        self.outage_for = outage_for

    def run(self, tool_input: str) -> ToolResult:
        if tool_input == self.outage_for:
            return ToolResult(tool=self.name, tool_input=tool_input, success=False,
                              error_type="SearchServiceError", error_message="simulated outage", duration_seconds=0.1)
        fake = [{"title": f"[SIMULATED] page about {tool_input}", "url": "[no real URL - simulated]"}]
        return ToolResult(tool=self.name, tool_input=tool_input, success=True, output=fake, duration_seconds=0.1)


class SimulatedLLM:
    """Shows how much evidence the orchestrator passed in, instead of calling Gemini."""

    def generate_text(self, prompt: str) -> LLMResponse:
        evidence = prompt.split("<evidence>")[1].split("</evidence>")[0]
        tasks = [line.split("]")[0] + "]" for line in evidence.splitlines() if line.startswith("[T")]
        text = f"[SIMULATED analysis] received evidence from {', '.join(tasks)} ({len(evidence)} chars)"
        return LLMResponse(text=text, model_version="simulated", attempts=1)


def make_trace() -> ExecutionTrace:
    plan = ExecutionPlan.model_validate({"goal": GOAL, "tasks": [
        {"id": "T1", "description": "Search solar growth in 2025.", "tool": "web_search",
         "tool_input": "solar energy capacity growth 2025", "expected_output": "Solar growth figures"},
        {"id": "T2", "description": "Search wind growth in 2025.", "tool": "web_search",
         "tool_input": "wind energy capacity growth 2025", "expected_output": "Wind growth figures"},
        {"id": "T3", "description": "Compare solar and wind findings.", "tool": "none",
         "depends_on": ["T1", "T2"], "expected_output": "Key differences with sources"},
        {"id": "T4", "description": "Calculate the growth difference.", "tool": "calculator",
         "depends_on": ["T3"], "expected_output": "A percentage"},
    ]})
    analysis = GoalAnalysis(objective=GOAL, key_topics=["solar energy", "wind energy"],
                            needs_calculation=True, in_scope=True)
    result = PlanningResult(goal=GOAL, analysis=analysis, plan=plan, model_version="(hand-written plan)", corrections=0)
    return ExecutionTrace.from_planning(result, listener=lambda e: print(f"  [live] {e.message}"))


def scenario(title: str, search: SimulatedSearch) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)
    trace = make_trace()
    Orchestrator({ToolName.WEB_SEARCH: search}, SimulatedLLM()).run(trace)  # calculator deliberately not registered here
    print()
    print(render_trace(trace, show_timeline=False))


def main() -> None:
    print("SIMULATED TOOLS + REAL ORCHESTRATOR - 0 API calls")
    scenario("SCENARIO A: searches work; T3 gets T1+T2 output; T4: calculator not registered in this demo",
             SimulatedSearch())
    scenario("SCENARIO B: T2 search keeps failing (retried) -> T3 continues with T1 only and says what is missing",
             SimulatedSearch(outage_for="wind energy capacity growth 2025"))


if __name__ == "__main__":
    main()
