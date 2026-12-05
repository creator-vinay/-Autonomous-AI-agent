"""Module 3 unit tests: Pydantic models block invalid plans and records."""

import pytest
from pydantic import ValidationError

from agent.models import (
    MAX_TASKS,
    ExecutionPlan,
    RecoveryAction,
    RecoveryEvent,
    Task,
    TaskStatus,
    ToolName,
    ToolResult,
)


def task(task_id="T1", tool="web_search", tool_input="solar capacity 2025", depends_on=None, **extra):
    return {
        "id": task_id,
        "description": f"Task {task_id} description",
        "tool": tool,
        "tool_input": tool_input,
        "expected_output": "A useful result",
        "depends_on": depends_on or [],
        **extra,
    }


def plan(*tasks):
    return {"goal": "Research renewable energy growth", "tasks": list(tasks)}


# ------------------------------------------------------------ valid plans ----


def test_valid_plan_with_all_three_tool_types():
    result = ExecutionPlan.model_validate(plan(
        task("T1", "web_search", "solar growth 2025"),
        task("T2", "calculator", None, ["T1"]),
        task("T3", "none", None, ["T1", "T2"]),
    ))
    assert [t.tool for t in result.tasks] == [ToolName.WEB_SEARCH, ToolName.CALCULATOR, ToolName.NONE]
    assert result.tasks[2].depends_on == ["T1", "T2"]


def test_ids_and_dependencies_are_normalised():
    result = ExecutionPlan.model_validate(plan(task(" t1 "), task("t2", "none", None, ["t1"])))
    assert result.tasks[0].id == "T1"
    assert result.tasks[1].depends_on == ["T1"]


def test_plan_parses_from_json_text():
    # This is exactly how Gemini's answer arrives: as a JSON string.
    raw = '{"goal": "g is a goal", "tasks": [{"id": "T1", "description": "Search the web", ' \
          '"tool": "web_search", "tool_input": "wind power", "expected_output": "Results list"}]}'
    result = ExecutionPlan.model_validate_json(raw)
    assert result.tasks[0].depends_on == []  # default filled in


# ---------------------------------------------------------- invalid plans ----


@pytest.mark.parametrize(
    "bad_plan, expected_message",
    [
        (plan(), "at least one task"),
        (plan(*[task(f"T{i}") for i in range(1, MAX_TASKS + 2)]), "maximum"),
        (plan(task("T1"), task("T1")), "duplicate task ids"),
        (plan(task("T1", depends_on=["T1"])), "depends on itself"),
        (plan(task("T1"), task("T2", depends_on=["T9"])), "unknown task"),
        (plan(task("T1", depends_on=["T2"]), task("T2", depends_on=["T1"])), "circular dependency"),
        (plan(task("Step-1")), "must look like T1"),
        (plan(task("T1", "web_search", None)), "needs a search query"),
        (plan(task("T1", "web_search", "   ")), "needs a search query"),
        (plan(task("T1", "teleport", None)), "Input should be"),  # unknown tool name
        (plan(task("T1", description="  ")), "meaningful sentence"),
    ],
)
def test_invalid_plans_are_rejected(bad_plan, expected_message):
    with pytest.raises(ValidationError, match=expected_message):
        ExecutionPlan.model_validate(bad_plan)


def test_longer_cycle_is_detected():
    bad = plan(
        task("T1", depends_on=["T3"]),
        task("T2", depends_on=["T1"]),
        task("T3", depends_on=["T2"]),
    )
    with pytest.raises(ValidationError, match="circular dependency"):
        ExecutionPlan.model_validate(bad)


@pytest.mark.parametrize("missing_field", ["id", "description", "tool", "expected_output"])
def test_missing_required_task_field_is_rejected(missing_field):
    broken = task()
    del broken[missing_field]
    with pytest.raises(ValidationError, match=missing_field):
        ExecutionPlan.model_validate(plan(broken))


@pytest.mark.parametrize("raw", ["", "not json", '{"goal": "x"', "[]", '{"goal": "x", "tasks": "T1"}'])
def test_malformed_json_is_rejected(raw):
    with pytest.raises(ValidationError):
        ExecutionPlan.model_validate_json(raw)


# ------------------------------------------------------ execution records ----


def test_task_status_has_all_required_states():
    assert {s.value for s in TaskStatus} == {
        "pending", "running", "completed", "failed", "retrying", "skipped"
    }


def test_successful_tool_result():
    result = ToolResult(tool="calculator", tool_input="10 / 4", success=True, output=2.5)
    assert result.output == 2.5
    assert result.timestamp.tzinfo is not None  # always timezone-aware (UTC)


def test_failed_tool_result_requires_error_message():
    with pytest.raises(ValidationError, match="error_message"):
        ToolResult(tool="web_search", tool_input="query", success=False)


def test_recovery_event_records_decision():
    event = RecoveryEvent(
        task_id="T1",
        attempt=1,
        error_type="EmptySearchResults",
        error_message="0 results",
        action=RecoveryAction.REVISE_INPUT,
        action_detail="revised query",
    )
    assert event.succeeded is None  # outcome not known yet
    assert event.model_dump(mode="json")["action"] == "revise_input"


def test_recovery_event_attempt_must_be_positive():
    with pytest.raises(ValidationError):
        RecoveryEvent(task_id="T1", attempt=0, error_type="X", error_message="x", action="abort")
