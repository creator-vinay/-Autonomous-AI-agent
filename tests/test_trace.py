"""Module 5 tests: execution trace state machine, recovery records, sanitizing, rendering.

No API calls: the planning result and tool results are built by hand.
"""

import json

import pytest

from agent.models import ExecutionPlan, GoalAnalysis, RecoveryAction, RecoveryEvent, TaskStatus, ToolName, ToolResult
from agent.planner import PlanningResult
from agent.sanitize import REDACTED, redact_secrets, short_text
from agent.trace import ExecutionTrace, TraceError, render_trace

GOAL = "Compare solar and wind energy growth in 2025 and calculate the percentage difference"
FAKE_KEY = "AIza" + "x" * 35  # same SHAPE as a Google API key, not a real one


def planning_result() -> PlanningResult:
    plan = ExecutionPlan.model_validate({
        "goal": GOAL,
        "tasks": [
            {"id": "T1", "description": "Search solar growth 2025", "tool": "web_search",
             "tool_input": "solar energy growth 2025", "expected_output": "Solar figures"},
            {"id": "T2", "description": "Search wind growth 2025", "tool": "web_search",
             "tool_input": "wind energy growth 2025", "expected_output": "Wind figures"},
            {"id": "T3", "description": "Calculate the percentage difference", "tool": "calculator",
             "expected_output": "A percentage", "depends_on": ["T1", "T2"]},
        ],
    })
    analysis = GoalAnalysis(objective="Compare solar and wind growth", key_topics=["solar", "wind"],
                            needs_calculation=True, in_scope=True)
    return PlanningResult(goal=GOAL, analysis=analysis, plan=plan, model_version="gemini-test",
                          corrections=1, corrected_errors=["R3: no search query mentions the goal's topics"])


def new_trace(listener=None) -> ExecutionTrace:
    return ExecutionTrace.from_planning(planning_result(), listener=listener)


def tool_ok(query="solar energy growth 2025") -> ToolResult:
    return ToolResult(tool=ToolName.WEB_SEARCH, tool_input=query, success=True, output=[], duration_seconds=1.2)


def tool_failed(message="search timed out after 10s") -> ToolResult:
    return ToolResult(tool=ToolName.WEB_SEARCH, tool_input="wind energy growth 2025", success=False,
                      error_type="SearchTimeoutError", error_message=message, duration_seconds=10.0)


def recovery(task_id="T2", action=RecoveryAction.RETRY_SAME, attempt=1, message="search timed out") -> RecoveryEvent:
    return RecoveryEvent(task_id=task_id, attempt=attempt, error_type="SearchTimeoutError",
                         error_message=message, action=action, action_detail="same query again")


# ---------------------------------------------------------------- creation ----


def test_new_trace_has_every_task_pending_in_plan_order():
    trace = new_trace()
    assert [r.task.id for r in trace.tasks] == ["T1", "T2", "T3"]
    assert all(r.status == TaskStatus.PENDING for r in trace.tasks)
    assert trace.planner_model == "gemini-test" and trace.planning_corrections == 1
    assert trace.events[0].kind == "plan" and "3 tasks" in trace.events[0].message
    assert trace.progress_line() == "0/3 completed, 3 pending"
    assert not trace.is_finished


# ------------------------------------------------------------- happy path ----


def test_task_runs_and_completes():
    trace = new_trace()
    trace.start("T1")
    trace.add_tool_result("T1", tool_ok())
    trace.complete("T1", "5 search results")

    rec = trace.record("T1")
    assert rec.status == TaskStatus.COMPLETED
    assert rec.attempts == 1 and len(rec.tool_results) == 1
    assert rec.summary == "5 search results"
    assert rec.duration_seconds is not None and rec.duration_seconds >= 0
    assert [e.kind for e in trace.events] == ["plan", "status", "tool", "status"]
    assert trace.progress_line() == "1/3 completed, 2 pending"


def test_whole_plan_finished():
    trace = new_trace()
    for task_id in ("T1", "T2"):
        trace.start(task_id)
        trace.complete(task_id, "done")
    trace.skip("T3", "no reliable figures found")
    assert trace.is_finished
    assert trace.counts()[TaskStatus.SKIPPED] == 1
    assert trace.record("T3").duration_seconds is None  # never started


# ------------------------------------------------- impossible transitions ----


@pytest.mark.parametrize(
    "steps, bad_step",
    [
        ([], lambda t: t.complete("T1", "done")),                       # pending -> completed
        ([], lambda t: t.fail("T1", "boom")),                           # pending -> failed
        ([lambda t: t.start("T1")], lambda t: t.start("T1")),           # running -> running
        ([lambda t: t.start("T1"), lambda t: t.complete("T1", "ok")],
         lambda t: t.start("T1")),                                      # completed is final
        ([lambda t: t.skip("T1", "x")], lambda t: t.start("T1")),       # skipped is final
    ],
)
def test_impossible_status_changes_are_rejected(steps, bad_step):
    trace = new_trace()
    for step in steps:
        step(trace)
    with pytest.raises(TraceError, match="cannot change status"):
        bad_step(trace)


def test_unknown_task_is_rejected():
    with pytest.raises(TraceError, match="unknown task id"):
        new_trace().start("T9")


def test_tool_result_needs_running_task():
    with pytest.raises(TraceError, match="not running"):
        new_trace().add_tool_result("T1", tool_ok())


# ---------------------------------------------------------------- recovery ----


def test_retry_then_success_marks_recovery_succeeded():
    trace = new_trace()
    trace.start("T2")
    trace.add_tool_result("T2", tool_failed())
    trace.recover("T2", recovery())
    assert trace.record("T2").status == TaskStatus.RETRYING
    assert trace.recovery_events[0].succeeded is None  # not known yet

    trace.start("T2")
    trace.add_tool_result("T2", tool_ok("wind energy growth 2025"))
    trace.complete("T2", "4 search results")

    rec = trace.record("T2")
    assert rec.status == TaskStatus.COMPLETED and rec.attempts == 2 and len(rec.tool_results) == 2
    assert trace.recovery_events[0].succeeded is True


def test_retry_then_failure_marks_recovery_not_succeeded():
    trace = new_trace()
    trace.start("T2")
    trace.recover("T2", recovery())
    trace.fail("T2", "still timing out")
    assert trace.recovery_events[0].succeeded is False


def test_skip_action_skips_task():
    trace = new_trace()
    trace.start("T3")
    trace.recover("T3", recovery("T3", RecoveryAction.SKIP_TASK))
    assert trace.record("T3").status == TaskStatus.SKIPPED
    assert trace.recovery_events[0].succeeded is False


def test_abort_action_fails_task():
    trace = new_trace()
    trace.start("T1")
    trace.recover("T1", recovery("T1", RecoveryAction.ABORT))
    assert trace.record("T1").status == TaskStatus.FAILED


def test_recovery_event_for_other_task_is_rejected():
    trace = new_trace()
    trace.start("T1")
    with pytest.raises(TraceError, match="is for T2"):
        trace.recover("T1", recovery("T2"))


def test_rejected_recovery_records_nothing():
    trace = new_trace()  # T1 is still pending, so recovery is impossible
    with pytest.raises(TraceError):
        trace.recover("T1", recovery("T1"))
    assert trace.recovery_events == []


# ---------------------------------------------------------------- listeners ----


def test_listener_receives_events_live_in_order():
    seen = []
    trace = new_trace(listener=lambda event: seen.append(event.message))
    trace.start("T1")
    trace.complete("T1", "done")
    assert seen[0].startswith("Plan created")
    assert seen[1].startswith("T1 RUNNING (attempt 1)")
    assert seen[2] == "T1 COMPLETED: done"


def test_late_listener_can_replay_earlier_events():
    """The runner subscribes the UI after the trace is built; it must still see "Plan created"."""
    trace = new_trace()
    trace.start("T1")
    seen = []
    trace.subscribe(lambda event: seen.append(event.message), replay=True)
    trace.complete("T1", "done")
    assert seen[0].startswith("Plan created") and seen[1].startswith("T1 RUNNING") and seen[2] == "T1 COMPLETED: done"
    trace.subscribe(lambda _e: 1 / 0, replay=True)  # a broken late listener must not raise either


def test_broken_listener_does_not_stop_the_agent():
    def broken(_event):
        raise RuntimeError("display crashed")

    trace = new_trace(listener=broken)
    trace.start("T1")  # must not raise
    assert trace.record("T1").status == TaskStatus.RUNNING


# ---------------------------------------------------------------- sanitizing ----


def test_redact_secrets():
    assert redact_secrets(f"key is {FAKE_KEY}!") == f"key is {REDACTED}!"
    assert redact_secrets("https://x.com/v1?key=abc123&q=solar") == f"https://x.com/v1?key={REDACTED}&q=solar"
    assert redact_secrets("solar energy growth") == "solar energy growth"


def test_short_text_collapses_and_truncates():
    assert short_text("a\n  b\tc") == "a b c"
    text = short_text("x" * 1000, limit=50)
    assert len(text) == 50 and text.endswith("...")


def test_secrets_never_reach_the_trace():
    trace = new_trace()
    trace.start("T2")
    trace.add_tool_result("T2", tool_failed(f"HTTP 400 for url ?key={FAKE_KEY}"))
    trace.recover("T2", recovery(message=f"leaked {FAKE_KEY}"))
    dumped = trace.model_dump_json() + render_trace(trace)
    assert FAKE_KEY not in dumped
    assert REDACTED in dumped


# ---------------------------------------------------------------- rendering ----


def test_render_shows_status_tools_recovery_and_timeline():
    trace = new_trace()
    trace.start("T2")
    trace.add_tool_result("T2", tool_failed())
    trace.recover("T2", recovery())
    trace.start("T2")
    trace.complete("T2", "4 search results")

    text = render_trace(trace)
    assert "[PENDING  ] T1 web_search" in text
    assert "[COMPLETED] T2 web_search" in text
    assert "after: T1, T2" in text
    assert "recovery: attempt 1 SearchTimeoutError -> retry_same (same query again) [recovered]" in text
    assert "result  : 4 search results" in text and "2 attempt(s)" in text
    assert "corrected: R3" in text
    assert "TIMELINE (UTC)" in text
    assert "TIMELINE" not in render_trace(trace, show_timeline=False)


def test_trace_exports_to_json_without_listeners():
    trace = new_trace(listener=lambda _e: None)
    trace.start("T1")
    data = json.loads(trace.model_dump_json())
    assert data["tasks"][0]["status"] == "running"
    assert "_listeners" not in data and "listeners" not in data
    assert ExecutionTrace.model_validate(data).record("T1").attempts == 1  # round trip
