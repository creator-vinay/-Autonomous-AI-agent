"""Module 10 tests: execution budget, early stop, cancel, and no retry without time."""

import os
import threading
from unittest import mock

import pytest

from agent.config import ConfigError, Settings, load_settings
from agent.limits import ExecutionBudget, ExecutionLimits
from agent.models import ExecutionPlan, GoalAnalysis, TaskStatus, ToolName, ToolResult
from agent.orchestrator import Orchestrator
from agent.planner import PlanningResult
from agent.trace import ExecutionTrace, render_trace

GOAL = "Compare solar and wind energy growth in 2025"


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Search:
    """Fake search; each call takes `seconds` on the fake clock; can always fail."""
    name = ToolName.WEB_SEARCH

    def __init__(self, clock=None, seconds=0.0, fail=False):
        self.clock, self.seconds, self.fail = clock, seconds, fail
        self.calls = 0

    def run(self, tool_input):
        self.calls += 1
        if self.clock:
            self.clock.now += self.seconds
        if self.fail:
            return ToolResult(tool=self.name, tool_input=tool_input, success=False,
                              error_type="SearchTimeoutError", error_message="timed out")
        return ToolResult(tool=self.name, tool_input=tool_input, success=True,
                          output=[{"title": "t", "url": "https://example.org", "snippet": "s"}])


def make_trace(n_tasks=4, listener=None):
    tasks = [{"id": f"T{i}", "description": f"Search number {i}", "tool": "web_search",
              "tool_input": f"solar query {i}", "expected_output": "Results"} for i in range(1, n_tasks + 1)]
    plan = ExecutionPlan.model_validate({"goal": GOAL, "tasks": tasks})
    analysis = GoalAnalysis(objective=GOAL, key_topics=["solar"], needs_calculation=False, in_scope=True)
    return ExecutionTrace.from_planning(
        PlanningResult(goal=GOAL, analysis=analysis, plan=plan, model_version="gemini-test", corrections=0),
        listener=listener)


def statuses(trace):
    return [r.status for r in trace.tasks]


# ------------------------------------------------------------------ budget ----


def test_budget_reasons():
    clock = FakeClock()
    count = {"llm": 0}
    budget = ExecutionBudget(ExecutionLimits(max_seconds=10, max_tool_calls=2, max_llm_requests=1),
                             llm_requests=lambda: count["llm"], clock=clock)
    assert budget.stop_reason(needs_tool=True, needs_llm=True) is None
    budget.record_tool_call(); budget.record_tool_call()
    assert budget.stop_reason(needs_tool=True) == "tool call limit reached (2)"
    assert budget.stop_reason() is None  # a step without tools may still run
    count["llm"] = 1
    assert budget.stop_reason(needs_llm=True) == "Gemini request limit reached (1)"
    clock.now = 10
    assert budget.stop_reason() == "time limit reached (10s)"
    budget.cancel.set()
    assert budget.stop_reason() == "cancelled by user"


def test_llm_requests_count_from_budget_start():
    count = {"llm": 5}
    budget = ExecutionBudget(llm_requests=lambda: count["llm"])
    count["llm"] = 7
    assert budget.llm_requests == 2
    assert budget.usage()["llm_requests"] == 2


# --------------------------------------------------------------- stopping ----


def test_tool_call_limit_stops_the_run_and_skips_the_rest():
    trace = make_trace(4)
    budget = ExecutionBudget(ExecutionLimits(max_tool_calls=2))
    Orchestrator({ToolName.WEB_SEARCH: Search()}, budget=budget, sleep=lambda _: None).run(trace)

    assert statuses(trace) == [TaskStatus.COMPLETED, TaskStatus.COMPLETED, TaskStatus.SKIPPED, TaskStatus.SKIPPED]
    assert trace.stop_reason == "tool call limit reached (2)"
    assert trace.record("T3").summary == "not run: execution stopped (tool call limit reached (2))"
    assert trace.is_finished
    assert "STOPPED    : tool call limit reached (2)" in render_trace(trace)


def test_time_limit_stops_the_run():
    clock = FakeClock()
    trace = make_trace(4)
    budget = ExecutionBudget(ExecutionLimits(max_seconds=25), clock=clock)
    Orchestrator({ToolName.WEB_SEARCH: Search(clock, seconds=10)}, budget=budget, sleep=lambda _: None).run(trace)
    assert statuses(trace)[:3] == [TaskStatus.COMPLETED] * 3   # started at 0s, 10s, 20s
    assert trace.record("T4").status == TaskStatus.SKIPPED      # 30s > 25s
    assert trace.stop_reason == "time limit reached (25s)"


def test_cancel_during_the_run():
    cancel = threading.Event()

    def stop_after_t1(event):
        if event.message.startswith("T1 COMPLETED"):
            cancel.set()   # like pressing a Stop button in the UI

    trace = make_trace(3, listener=stop_after_t1)
    Orchestrator({ToolName.WEB_SEARCH: Search()}, budget=ExecutionBudget(cancel=cancel)).run(trace)
    assert statuses(trace) == [TaskStatus.COMPLETED, TaskStatus.SKIPPED, TaskStatus.SKIPPED]
    assert trace.stop_reason == "cancelled by user"


def test_no_retry_when_the_wait_would_pass_the_time_limit():
    clock = FakeClock()
    trace = make_trace(1)
    budget = ExecutionBudget(ExecutionLimits(max_seconds=11), clock=clock)
    search = Search(clock, seconds=10, fail=True)
    slept = []
    Orchestrator({ToolName.WEB_SEARCH: search}, budget=budget, sleep=slept.append).run(trace)

    assert search.calls == 1 and slept == []      # 2s wait > 1s left -> no retry
    rec = trace.record("T1")
    assert rec.status == TaskStatus.FAILED
    assert rec.summary.endswith("(no retry: not enough time left for a 2s retry wait)")


def test_no_retry_when_the_tool_budget_is_used_up():
    trace = make_trace(1)
    search = Search(fail=True)
    Orchestrator({ToolName.WEB_SEARCH: search}, budget=ExecutionBudget(ExecutionLimits(max_tool_calls=1)),
                 sleep=lambda _: None).run(trace)
    assert search.calls == 1
    assert "no retry: tool call limit reached (1)" in trace.record("T1").summary


def test_stop_is_recorded_once_and_keeps_finished_work():
    trace = make_trace(2)
    trace.start("T1"); trace.complete("T1", "done")
    trace.stop("time limit reached (1s)")
    trace.stop("cancelled by user")  # ignored: already stopped
    assert trace.stop_reason == "time limit reached (1s)"
    assert statuses(trace) == [TaskStatus.COMPLETED, TaskStatus.SKIPPED]


# ------------------------------------------------------------------ config ----


@pytest.fixture
def clean_env():
    with mock.patch.dict(os.environ, clear=True):
        yield


def test_limits_from_env(tmp_path, clean_env):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=test-key\nAGENT_MAX_SECONDS=60\nAGENT_MAX_TOOL_CALLS=5\nAGENT_MAX_LLM_REQUESTS=4\n")
    limits = ExecutionLimits.from_settings(load_settings(env))
    assert (limits.max_seconds, limits.max_tool_calls, limits.max_llm_requests) == (60, 5, 4)


def test_limits_defaults_and_validation(tmp_path, clean_env):
    assert ExecutionLimits.from_settings(Settings(gemini_api_key="k")) == ExecutionLimits(300, 20, 15)
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=test-key\nAGENT_MAX_TOOL_CALLS=0\n")
    with pytest.raises(ConfigError, match="AGENT_MAX_TOOL_CALLS must be >= 1"):
        load_settings(env)
