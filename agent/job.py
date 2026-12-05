"""Run the agent in a background thread, so a UI can show live progress and offer a Stop button.

Why a thread: Streamlit re-runs the whole script on every click. If the agent ran inside the
script, a click would interrupt it mid-step and the trace, log and report would be lost.
In a thread the agent keeps running; Stop only sets the cancel Event. The agent then finishes
the current step, marks the remaining tasks SKIPPED ("cancelled by user") and still writes
its log and report.

The thread never calls Streamlit: it only stores events and the result for the UI to read.
"""

import logging
import threading

from agent.config import Settings
from agent.runner import RunResult, run_agent
from agent.sanitize import redact_secrets
from agent.trace import ExecutionTrace, TraceEvent, render_trace

logger = logging.getLogger(__name__)


class AgentJob:
    def __init__(self, goal: str, settings: Settings, **run_kwargs):
        self.goal = goal
        self.settings = settings
        self._run_kwargs = run_kwargs        # e.g. client, tools, log_dir (tests use fakes)
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._events: list[TraceEvent] = []
        self._thread = threading.Thread(target=self._work, name="agent-run", daemon=True)
        self.result: RunResult | None = None
        self.error: str | None = None        # "ErrorType: message" if the run could not finish
        self.plan_text: str | None = None    # the plan as made BEFORE execution (all tasks pending)

    def start(self) -> "AgentJob":
        self._thread.start()
        return self

    def _on_plan(self, trace: ExecutionTrace) -> None:
        self.plan_text = render_trace(trace, show_timeline=False)  # a snapshot: the trace keeps changing

    def _on_event(self, event: TraceEvent) -> None:
        with self._lock:
            self._events.append(event)

    def _work(self) -> None:
        try:
            self.result = run_agent(self.goal, self.settings, on_event=self._on_event, on_plan=self._on_plan,
                                    cancel=self._cancel, **self._run_kwargs)
        except Exception as exc:  # planning errors (bad goal, quota, ...) or a bug: show it, never hang
            self.error = f"{type(exc).__name__}: {redact_secrets(str(exc))}"
            logger.warning("Agent run ended with %s", type(exc).__name__)

    def cancel(self) -> None:
        """Ask the agent to stop after its current step."""
        self._cancel.set()

    @property
    def cancel_requested(self) -> bool:
        return self._cancel.is_set()

    @property
    def running(self) -> bool:
        return self._thread.is_alive()

    @property
    def done(self) -> bool:
        return self._thread.ident is not None and not self._thread.is_alive()

    def events(self) -> list[TraceEvent]:
        with self._lock:
            return list(self._events)

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the run ends (for tests and scripts). True if it ended."""
        self._thread.join(timeout)
        return self.done
