"""Pydantic data models shared by the whole agent.

Rule: if an ExecutionPlan object exists, it is valid. All checks happen when it is
created, so an invalid plan can never reach the orchestrator.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_TASKS = 8  # hard upper limit on plan size (keeps API/tool usage bounded)


# --------------------------------------------------------------- enums ----

class ToolName(str, Enum):
    WEB_SEARCH = "web_search"   # DuckDuckGo search (Module 7)
    CALCULATOR = "calculator"   # safe math evaluator (Module 8)
    NONE = "none"               # no tool: the LLM works on outputs of earlier tasks (e.g. compare, summarise)


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    RETRYING = "retrying"
    SKIPPED = "skipped"


class RecoveryAction(str, Enum):
    RETRY_SAME = "retry_same"            # same input again (e.g. after a timeout)
    REVISE_INPUT = "revise_input"        # changed input (e.g. a new search query)
    REQUEST_CORRECTION = "request_correction"  # ask the LLM to fix malformed output
    SKIP_TASK = "skip_task"
    ABORT = "abort"


# ------------------------------------------------------ goal analysis ----

class GoalAnalysis(BaseModel):
    """The planner's understanding of the user's goal (shown to the user before execution)."""

    objective: str = Field(description="The user's objective restated clearly in one sentence.")
    key_topics: list[str] = Field(description="2 to 5 short topics or entities the research must cover.")
    needs_calculation: bool = Field(
        description="True only if the goal asks for numbers to be calculated or compared numerically."
    )
    in_scope: bool = Field(
        description=(
            "True if this is a research/analysis goal that web search and calculation can serve. "
            "False for e.g. creative writing, personal advice, or harmful requests."
        )
    )
    scope_note: str | None = Field(
        default=None, description="If in_scope is false: one sentence explaining why. Otherwise null."
    )


# ---------------------------------------------------------------- plan ----

class Task(BaseModel):
    id: str = Field(description="Task ID in the form T1, T2, T3 ...")
    description: str = Field(description="What this task does, in one sentence.")
    tool: ToolName = Field(description="Tool to use. Use 'none' when no external tool is needed.")
    tool_input: str | None = Field(
        default=None,
        description=(
            "For web_search: the search query (required). For calculator: an expression only if all "
            "numbers are already known, otherwise null. For none: null."
        ),
    )
    expected_output: str = Field(description="What a successful result of this task looks like.")
    depends_on: list[str] = Field(
        default_factory=list, description="IDs of tasks that must finish before this one starts."
    )

    @field_validator("id")
    @classmethod
    def id_format(cls, value: str) -> str:
        value = value.strip().upper()
        if not (value.startswith("T") and value[1:].isdigit()):
            raise ValueError(f"task id must look like T1, T2 ...; got {value!r}")
        return value

    @field_validator("description", "expected_output")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if len(value.strip()) < 5:
            raise ValueError("must be a meaningful sentence (at least 5 characters)")
        return value.strip()

    @field_validator("depends_on")
    @classmethod
    def normalise_dependency_ids(cls, value: list[str]) -> list[str]:
        return [dep.strip().upper() for dep in value]

    @model_validator(mode="after")
    def search_needs_query(self) -> "Task":
        if self.tool == ToolName.WEB_SEARCH and not (self.tool_input and self.tool_input.strip()):
            raise ValueError(f"task {self.id}: web_search task needs a search query in tool_input")
        return self


class ExecutionPlan(BaseModel):
    goal: str = Field(description="The user's goal, restated clearly in one sentence.")
    tasks: list[Task] = Field(description=f"Ordered list of 1 to {MAX_TASKS} tasks.")

    @model_validator(mode="after")
    def check_plan_structure(self) -> "ExecutionPlan":
        if not self.tasks:
            raise ValueError("plan must contain at least one task")
        if len(self.tasks) > MAX_TASKS:
            raise ValueError(f"plan has {len(self.tasks)} tasks; maximum is {MAX_TASKS}")

        ids = [task.id for task in self.tasks]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise ValueError(f"duplicate task ids: {duplicates}")

        known = set(ids)
        for task in self.tasks:
            if task.id in task.depends_on:
                raise ValueError(f"task {task.id} depends on itself")
            unknown = [dep for dep in task.depends_on if dep not in known]
            if unknown:
                raise ValueError(f"task {task.id} depends on unknown task(s): {unknown}")

        cycle = _find_cycle({task.id: task.depends_on for task in self.tasks})
        if cycle:
            raise ValueError(f"circular dependency: {' -> '.join(cycle)}")
        return self


def _find_cycle(graph: dict[str, list[str]]) -> list[str] | None:
    """Return one dependency cycle (e.g. ['T1', 'T2', 'T1']) or None. Depth-first search."""
    visiting, done = set(), set()

    def visit(node: str, path: list[str]) -> list[str] | None:
        if node in visiting:
            return path[path.index(node):] + [node]
        if node in done:
            return None
        visiting.add(node)
        for dep in graph.get(node, []):
            cycle = visit(dep, path + [node])
            if cycle:
                return cycle
        visiting.remove(node)
        done.add(node)
        return None

    for start in graph:
        cycle = visit(start, [])
        if cycle:
            return cycle
    return None


# ------------------------------------------------------------ evidence ----

class SearchResult(BaseModel):
    """One web search hit. Only real URLs returned by the search engine are ever stored."""

    title: str
    url: str
    snippet: str = ""

    @field_validator("url")
    @classmethod
    def http_url(cls, value: str) -> str:
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError(f"url must start with http:// or https://, got {value[:50]!r}")
        return value


# ------------------------------------------------------ execution records ----

def _now() -> datetime:
    return datetime.now(timezone.utc)


class ToolResult(BaseModel):
    """Outcome of ONE tool call. Failures are recorded too, never hidden."""

    tool: ToolName
    tool_input: str
    success: bool
    output: Any = None              # tool-specific data, e.g. list of search results or a number
    error_type: str | None = None   # e.g. "SearchTimeoutError"
    error_message: str | None = None
    duration_seconds: float = 0.0
    timestamp: datetime = Field(default_factory=_now)

    @model_validator(mode="after")
    def failure_needs_error(self) -> "ToolResult":
        if not self.success and not self.error_message:
            raise ValueError("a failed ToolResult must include error_message")
        return self


class RecoveryEvent(BaseModel):
    """One recovery decision: what failed, what we did about it, and whether it worked."""

    task_id: str
    attempt: int = Field(ge=1)
    error_type: str
    error_message: str
    action: RecoveryAction
    action_detail: str = ""         # e.g. "revised query: 'solar capacity 2026 statistics'"
    succeeded: bool | None = None   # None = outcome not known yet
    timestamp: datetime = Field(default_factory=_now)
