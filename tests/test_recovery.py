"""Module 9 tests: recovery policy, query revision, fault injection, orchestrator recovery.

Fake tools only: no network, no API calls, no real waiting.
"""

import pytest

from agent.calculator import CalculatorTool
from agent.fault_injection import FaultInjectingTool
from agent.models import ExecutionPlan, GoalAnalysis, RecoveryAction, Task, TaskStatus, ToolName, ToolResult
from agent.orchestrator import Orchestrator
from agent.planner import PlanningResult
from agent.recovery import MAX_ATTEMPTS, RecoveryPolicy, simplify_query
from agent.trace import ExecutionTrace, render_trace

GOAL = "Compare solar and wind energy growth in 2025"
SEARCH = Task(id="T1", tool="web_search", tool_input="solar energy capacity growth 2025 statistics",
              description="Search solar growth", expected_output="Figures")
CALC = Task(id="T2", tool="calculator", tool_input="1/0", description="Divide something", expected_output="A number")


def failed(error_type, tool=ToolName.WEB_SEARCH, tool_input="solar energy capacity growth 2025 statistics"):
    return ToolResult(tool=tool, tool_input=tool_input, success=False, error_type=error_type, error_message="boom")


def decide(task, error_type, attempt, **kwargs):
    tool = task.tool
    return RecoveryPolicy().decide(task, failed(error_type, tool, kwargs.get("tool_input", task.tool_input)), attempt)


# ------------------------------------------------------------- the policy ----


@pytest.mark.parametrize("error", ["SearchTimeoutError", "SearchRateLimitError", "SearchServiceError"])
def test_temporary_search_errors_retry_same_query_with_growing_wait(error):
    first, second = decide(SEARCH, error, 1), decide(SEARCH, error, 2)
    assert (first.action, first.delay_seconds) == (RecoveryAction.RETRY_SAME, 2.0)
    assert (second.action, second.delay_seconds) == (RecoveryAction.RETRY_SAME, 4.0)
    assert decide(SEARCH, error, MAX_ATTEMPTS) is None  # bounded


def test_no_results_retries_once_then_revises_the_query():
    first = decide(SEARCH, "NoResultsError", 1)
    assert first.action == RecoveryAction.RETRY_SAME  # often temporary (seen live in Module 7)
    second = decide(SEARCH, "NoResultsError", 2)
    assert second.action == RecoveryAction.REVISE_INPUT
    assert second.new_input == "solar energy capacity growth 2025"
    assert "new query" in second.detail


def test_too_long_query_is_revised_immediately_without_waiting():
    long_query = "solar " + "energy capacity growth statistics " * 20
    decision = decide(SEARCH, "InvalidQueryError", 1, tool_input=long_query)
    assert decision.action == RecoveryAction.REVISE_INPUT
    assert decision.delay_seconds == 0
    assert decision.new_input == "solar energy capacity growth energy capacity"


def test_empty_query_cannot_be_revised():
    assert decide(SEARCH, "InvalidQueryError", 1, tool_input="") is None


@pytest.mark.parametrize(
    "error",
    ["MathError", "InvalidExpressionError", "MissingDataError", "ToolNotAvailableError",
     "MissingInputError", "LLMQuotaExhaustedError", "LLMOutputValidationError"],
)
def test_errors_that_retrying_cannot_fix_are_not_retried(error):
    assert decide(CALC, error, 1) is None


def test_unexpected_crash_is_retried_exactly_once():
    assert decide(CALC, "RuntimeError", 1).action == RecoveryAction.RETRY_SAME
    assert decide(CALC, "RuntimeError", 2) is None


@pytest.mark.parametrize(
    "query, expected",
    [
        ("latest solar energy capacity growth 2025 statistics", "solar energy capacity growth 2025"),
        ("What is the growth of wind energy in India", "growth wind energy India"),
        ("xqzvjw kplmnrt zzqqyy vbnmw 9981723", "xqzvjw kplmnrt zzqqyy vbnmw"),  # drops last word
        ("solar wind", None),                                                 # nothing to change
        ("", None),
    ],
)
def test_simplify_query(query, expected):
    assert simplify_query(query) == expected


# --------------------------------------------------------- fault injection ----


class EchoSearch:
    name = ToolName.WEB_SEARCH

    def __init__(self, empty_for=()):
        self.calls: list[str] = []
        self.empty_for = set(empty_for)

    def run(self, tool_input):
        self.calls.append(tool_input)
        if tool_input in self.empty_for:
            return ToolResult(tool=self.name, tool_input=tool_input, success=False,
                              error_type="NoResultsError", error_message="no results found")
        return ToolResult(tool=self.name, tool_input=tool_input, success=True,
                          output=[{"title": "t", "url": "https://example.org/x", "snippet": "s"}])


def test_fault_injection_is_labelled_and_then_uses_the_real_tool():
    real = EchoSearch()
    tool = FaultInjectingTool(real, [("SearchTimeoutError", "simulated timeout")])
    first, second = tool.run("q one two"), tool.run("q one two")
    assert first.success is False and first.error_message == "[INDUCED] simulated timeout"
    assert second.success is True
    assert real.calls == ["q one two"]  # the injected failure never reached the real tool
    assert tool.injected == 1 and tool.name == ToolName.WEB_SEARCH


# ------------------------------------------------------ orchestrator flow ----


def make_trace(*tasks):
    plan = ExecutionPlan.model_validate({"goal": GOAL, "tasks": list(tasks)})
    analysis = GoalAnalysis(objective=GOAL, key_topics=["solar"], needs_calculation=False, in_scope=True)
    return ExecutionTrace.from_planning(
        PlanningResult(goal=GOAL, analysis=analysis, plan=plan, model_version="gemini-test", corrections=0))


def search_task(task_id, query, depends_on=()):
    return {"id": task_id, "description": f"Search {task_id}", "tool": "web_search", "tool_input": query,
            "expected_output": "Results", "depends_on": list(depends_on)}


def run(trace, tools):
    slept: list[float] = []
    Orchestrator(tools, sleep=slept.append).run(trace)
    return slept


def test_induced_timeout_recovers_on_retry():
    real = EchoSearch()
    trace = make_trace(search_task("T1", "solar energy growth 2025"))
    slept = run(trace, {ToolName.WEB_SEARCH: FaultInjectingTool(real, [("SearchTimeoutError", "timeout")])})

    rec = trace.record("T1")
    assert rec.status == TaskStatus.COMPLETED and rec.attempts == 2
    assert slept == [2.0]
    event = trace.recovery_events[0]
    assert (event.attempt, event.error_type, event.action) == (1, "SearchTimeoutError", RecoveryAction.RETRY_SAME)
    assert event.error_message == "[INDUCED] timeout"
    assert event.succeeded is True
    assert "[recovered]" in render_trace(trace)


def test_no_results_retry_then_revised_query_succeeds():
    query = "latest solar energy capacity growth 2025 statistics"
    real = EchoSearch(empty_for={query})
    trace = make_trace(search_task("T1", query))
    slept = run(trace, {ToolName.WEB_SEARCH: real})

    assert real.calls == [query, query, "solar energy capacity growth 2025"]
    assert slept == [2.0, 4.0]
    assert [e.action for e in trace.recovery_events] == [RecoveryAction.RETRY_SAME, RecoveryAction.REVISE_INPUT]
    rec = trace.record("T1")
    assert rec.status == TaskStatus.COMPLETED and rec.attempts == 3
    assert rec.tool_results[-1].tool_input == "solar energy capacity growth 2025"
    assert trace.tasks[0].task.tool_input == query  # the plan itself is not rewritten


def test_hopeless_search_gives_up_and_dependents_are_skipped():
    query = "xqzvjw kplmnrt zzqqyy vbnmw 9981723"
    real = EchoSearch(empty_for={query, "xqzvjw kplmnrt zzqqyy vbnmw"})
    trace = make_trace(search_task("T1", query),
                       {"id": "T2", "description": "Calculate from T1", "tool": "calculator",
                        "expected_output": "A number", "depends_on": ["T1"]})
    run(trace, {ToolName.WEB_SEARCH: real})

    assert len(real.calls) == MAX_ATTEMPTS
    assert trace.record("T1").status == TaskStatus.FAILED
    assert trace.record("T2").status == TaskStatus.SKIPPED
    assert all(e.succeeded is False for e in trace.recovery_events)


def test_math_error_is_not_retried():
    trace = make_trace(search_task("T1", "solar energy growth 2025"),
                       {"id": "T2", "description": "Divide by zero", "tool": "calculator", "tool_input": "1/0",
                        "expected_output": "A number"})
    slept = run(trace, {ToolName.WEB_SEARCH: EchoSearch(), ToolName.CALCULATOR: CalculatorTool()})
    rec = trace.record("T2")
    assert rec.status == TaskStatus.FAILED and rec.attempts == 1
    assert trace.recovery_events == [] and slept == []
