"""Execution trace: the live, user-visible record of what the agent planned and did.

The orchestrator (Module 6) calls start / add_tool_result / recover / complete / fail /
skip. The CLI, the Streamlit UI (Module 12) and the report (Module 11) only READ it.

Only allowed status changes are accepted, so the trace can never tell an impossible
story (e.g. a task "completed" that never ran). The trace shows decisions and results
(tool, input, outcome, recovery action), not the model's hidden reasoning, and all
outside text is shortened and scrubbed of secrets.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field, PrivateAttr

from agent.models import RecoveryAction, RecoveryEvent, Task, TaskStatus, ToolResult
from agent.sanitize import redact_secrets, short_text

if TYPE_CHECKING:  # only for type hints; avoids a circular import with the planner
    from agent.planner import PlanningResult

logger = logging.getLogger(__name__)

MAX_SUMMARY_CHARS = 1000  # stored reason; render_trace shows 300, the report shows all

S = TaskStatus
ALLOWED_TRANSITIONS: dict[TaskStatus, set[TaskStatus]] = {
    S.PENDING: {S.RUNNING, S.SKIPPED},
    S.RUNNING: {S.COMPLETED, S.FAILED, S.RETRYING, S.SKIPPED},
    S.RETRYING: {S.RUNNING, S.FAILED, S.SKIPPED},
    S.COMPLETED: set(),
    S.FAILED: set(),
    S.SKIPPED: set(),
}
FINAL_STATUSES = {S.COMPLETED, S.FAILED, S.SKIPPED}
RETRY_ACTIONS = {RecoveryAction.RETRY_SAME, RecoveryAction.REVISE_INPUT, RecoveryAction.REQUEST_CORRECTION}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class TraceError(Exception):
    """An impossible trace update was requested. This is a bug in the caller, not a user error."""


class TraceEvent(BaseModel):
    """One line of the timeline."""

    timestamp: datetime = Field(default_factory=_now)
    task_id: str | None = None  # None = plan-level event
    kind: str                   # "plan" | "status" | "tool" | "recovery"
    message: str


class TaskRecord(BaseModel):
    """A planned task plus everything that happened to it."""

    task: Task
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    summary: str | None = None  # result (completed) or full reason (failed / skipped), max 1000 chars
    notes: list[str] = Field(default_factory=list)  # e.g. "continues with partial evidence"
    tool_results: list[ToolResult] = Field(default_factory=list)

    @property
    def duration_seconds(self) -> float | None:
        if self.started_at and self.finished_at:
            return (self.finished_at - self.started_at).total_seconds()
        return None


TraceListener = Callable[[TraceEvent], None]


class ExecutionTrace(BaseModel):
    goal: str
    objective: str
    key_topics: list[str]
    needs_calculation: bool
    planner_model: str | None
    planning_corrections: int = 0
    planning_errors: list[str] = Field(default_factory=list)
    tasks: list[TaskRecord]
    recovery_events: list[RecoveryEvent] = Field(default_factory=list)
    events: list[TraceEvent] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=_now)
    stop_reason: str | None = None  # set when the run was stopped early (limit reached, cancelled)
    _listeners: list[TraceListener] = PrivateAttr(default_factory=list)  # not saved in JSON

    # ------------------------------------------------------------ creation ----

    @classmethod
    def from_planning(cls, result: "PlanningResult", listener: TraceListener | None = None) -> "ExecutionTrace":
        trace = cls(
            goal=result.goal,
            objective=result.analysis.objective,
            key_topics=result.analysis.key_topics,
            needs_calculation=result.analysis.needs_calculation,
            planner_model=result.model_version,
            planning_corrections=result.corrections,
            planning_errors=[short_text(e) for e in result.corrected_errors],
            tasks=[TaskRecord(task=task) for task in result.plan.tasks],
        )
        if listener:
            trace.subscribe(listener)
        trace._emit(
            None, "plan",
            f"Plan created: {len(trace.tasks)} tasks by {result.model_version} "
            f"({result.corrections} correction(s))",
        )
        return trace

    def subscribe(self, listener: TraceListener, replay: bool = False) -> None:
        """Get every new TraceEvent as it happens (CLI printing, Streamlit refresh).

        replay=True first sends the events that already happened (e.g. "Plan created",
        which is emitted while the trace is being built).
        """
        if replay:
            for event in list(self.events):
                self._notify(listener, event)
        self._listeners.append(listener)

    # -------------------------------------------------------- orchestrator API ----

    def record(self, task_id: str) -> TaskRecord:
        for task_record in self.tasks:
            if task_record.task.id == task_id:
                return task_record
        raise TraceError(f"unknown task id {task_id!r}")

    def start(self, task_id: str) -> None:
        rec = self.record(task_id)
        self._move(rec, S.RUNNING)
        rec.attempts += 1
        rec.started_at = rec.started_at or _now()
        self._emit(task_id, "status", f"{task_id} RUNNING (attempt {rec.attempts}): {rec.task.description}")

    def add_tool_result(self, task_id: str, result: ToolResult) -> None:
        rec = self.record(task_id)
        if rec.status != S.RUNNING:
            raise TraceError(f"task {task_id}: tool result added while {rec.status.value}, not running")
        if result.error_message:
            result = result.model_copy(update={"error_message": redact_secrets(result.error_message)})
        rec.tool_results.append(result)
        outcome = "ok" if result.success else f"FAILED {result.error_type}: {result.error_message}"
        self._emit(
            task_id, "tool",
            f"{task_id} {result.tool.value}({result.tool_input!r}) -> {outcome} [{result.duration_seconds:.1f}s]",
        )

    def recover(self, task_id: str, event: RecoveryEvent) -> None:
        """Record a recovery decision and move the task to the matching status.

        retry_same / revise_input / request_correction -> RETRYING (call start() again next)
        skip_task -> SKIPPED, abort -> FAILED
        """
        if event.task_id != task_id:
            raise TraceError(f"recovery event is for {event.task_id}, not {task_id}")
        rec = self.record(task_id)
        if rec.status != S.RUNNING:  # check BEFORE recording anything
            raise TraceError(f"task {task_id}: recovery needs a running task, it is {rec.status.value}")
        event = event.model_copy(update={
            "error_message": short_text(event.error_message),
            "action_detail": short_text(event.action_detail),
        })
        if event.action in RETRY_ACTIONS:
            self._move(rec, S.RETRYING)
        else:  # skip / abort: the task was NOT recovered
            event = event.model_copy(update={"succeeded": False})
        self.recovery_events.append(event)
        detail = f" ({event.action_detail})" if event.action_detail else ""
        self._emit(
            task_id, "recovery",
            f"{task_id} attempt {event.attempt} failed with {event.error_type}: {event.error_message} "
            f"-> recovery: {event.action.value}{detail}",
        )
        if event.action == RecoveryAction.SKIP_TASK:
            self._finish(rec, S.SKIPPED, f"{event.error_type}: {event.error_message}")
        elif event.action == RecoveryAction.ABORT:
            self._finish(rec, S.FAILED, f"{event.error_type}: {event.error_message}")

    def note(self, task_id: str, message: str) -> None:
        """Record something the user should know about a task (does not change its status)."""
        message = short_text(message)
        self.record(task_id).notes.append(message)
        self._emit(task_id, "note", f"{task_id} note: {message}")

    def complete(self, task_id: str, summary: str) -> None:
        self._finish(self.record(task_id), S.COMPLETED, summary)

    def fail(self, task_id: str, error: str) -> None:
        self._finish(self.record(task_id), S.FAILED, error)

    def skip(self, task_id: str, reason: str) -> None:
        """E.g. 'T3 skipped because its dependency T2 failed'."""
        self._finish(self.record(task_id), S.SKIPPED, reason)

    def stop(self, reason: str) -> None:
        """Stop the run early: every task that has not started is SKIPPED with the reason."""
        if self.stop_reason is not None:
            return
        self.stop_reason = short_text(reason)
        self._emit(None, "plan", f"Execution stopped: {self.stop_reason}")
        for rec in self.tasks:
            if rec.status == S.PENDING:
                self._finish(rec, S.SKIPPED, f"not run: execution stopped ({self.stop_reason})")

    # ------------------------------------------------------------- reading ----

    def counts(self) -> dict[TaskStatus, int]:
        result = {status: 0 for status in TaskStatus}
        for rec in self.tasks:
            result[rec.status] += 1
        return result

    @property
    def is_finished(self) -> bool:
        return all(rec.status in FINAL_STATUSES for rec in self.tasks)

    def progress_line(self) -> str:
        counts = self.counts()
        parts = [f"{counts[S.COMPLETED]}/{len(self.tasks)} completed"]
        parts += [f"{n} {status.value}" for status, n in counts.items() if n and status != S.COMPLETED]
        return ", ".join(parts)

    # ------------------------------------------------------------ internals ----

    def _move(self, rec: TaskRecord, new_status: TaskStatus) -> None:
        if new_status not in ALLOWED_TRANSITIONS[rec.status]:
            raise TraceError(
                f"task {rec.task.id}: cannot change status from {rec.status.value} to {new_status.value}"
            )
        rec.status = new_status

    def _finish(self, rec: TaskRecord, status: TaskStatus, summary: str) -> None:
        self._move(rec, status)
        rec.finished_at = _now()
        rec.summary = short_text(summary, MAX_SUMMARY_CHARS)  # the report shows it in full
        # A retry "succeeded" if the task finally completed, otherwise it did not.
        for event in self.recovery_events:
            if event.task_id == rec.task.id and event.succeeded is None:
                event.succeeded = status == S.COMPLETED
        self._emit(rec.task.id, "status", f"{rec.task.id} {status.value.upper()}: {rec.summary}")

    def _emit(self, task_id: str | None, kind: str, message: str) -> TraceEvent:
        event = TraceEvent(task_id=task_id, kind=kind, message=short_text(message, limit=500))
        self.events.append(event)
        for listener in list(self._listeners):
            self._notify(listener, event)
        return event

    @staticmethod
    def _notify(listener: TraceListener, event: TraceEvent) -> None:
        try:
            listener(event)
        except Exception as exc:  # a broken display must never stop the agent
            logger.warning("Trace listener failed: %s", type(exc).__name__)


# --------------------------------------------------------------- rendering ----

def render_trace(trace: ExecutionTrace, show_timeline: bool = True) -> str:
    """Plain-text view of the trace for the terminal (Streamlit gets its own view later)."""
    lines = [
        f"GOAL       : {trace.goal}",
        f"OBJECTIVE  : {trace.objective}",
        f"TOPICS     : {', '.join(trace.key_topics)}",
        f"CALCULATION: {'needed' if trace.needs_calculation else 'not needed'}",
        f"PLANNER    : {trace.planner_model} | corrections: {trace.planning_corrections}",
    ]
    lines += [f"  corrected: {error}" for error in trace.planning_errors]
    lines.append(f"PROGRESS   : {trace.progress_line()}")
    if trace.stop_reason:
        lines.append(f"STOPPED    : {trace.stop_reason}")
    lines += ["", "PLAN"]

    pad = " " * 14
    for rec in trace.tasks:
        task = rec.task
        deps = ", ".join(task.depends_on) or "-"
        lines.append(
            f"  [{rec.status.value.upper():<9}] {task.id} {task.tool.value:<10} after: {deps:<8} {task.description}"
        )
        if task.tool_input:
            lines.append(f"{pad}input   : {short_text(task.tool_input, 200)}")
        lines.append(f"{pad}expects : {task.expected_output}")
        lines += [f"{pad}note    : {note}" for note in rec.notes]
        for event in (e for e in trace.recovery_events if e.task_id == task.id):
            outcome = {True: "recovered", False: "not recovered", None: "in progress"}[event.succeeded]
            detail = f" ({event.action_detail})" if event.action_detail else ""
            lines.append(
                f"{pad}recovery: attempt {event.attempt} {event.error_type} -> {event.action.value}{detail} [{outcome}]"
            )
        if rec.status == S.COMPLETED and rec.tool_results:
            output = rec.tool_results[-1].output
            for fig in output.get("figures", []) if isinstance(output, dict) else []:
                lines.append(
                    f"{pad}figure  : {fig['name']} = {fig['value']:g} from {fig['source_task']} "
                    f"{fig['url']} \"{short_text(fig['quote'], 100)}\""
                )
        if rec.summary:
            label = "result  " if rec.status == S.COMPLETED else "reason  "
            timing = f" ({rec.duration_seconds:.1f}s, {rec.attempts} attempt(s))" if rec.duration_seconds is not None else ""
            lines.append(f"{pad}{label}: {short_text(rec.summary)}{timing}")  # terminal: 300 chars

    if show_timeline and trace.events:
        lines += ["", "TIMELINE (UTC)"]
        lines += [f"  {event.timestamp:%H:%M:%S}  {event.message}" for event in trace.events]
    return "\n".join(lines)
