"""Execution budget for one agent run: time, tool calls and Gemini requests, plus cancel.

The orchestrator asks `stop_reason()` before every step (new task or retry). Once a limit
is reached the run stops cleanly: remaining tasks are SKIPPED with the reason, and nothing
already found is thrown away. A single step that is already running is allowed to finish,
so a limit can be passed by that one step (e.g. an LLM correction).
"""

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from agent.config import DEFAULT_MAX_LLM_REQUESTS, DEFAULT_MAX_RUN_SECONDS, DEFAULT_MAX_TOOL_CALLS, Settings


@dataclass(frozen=True)
class ExecutionLimits:
    max_seconds: float = DEFAULT_MAX_RUN_SECONDS
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS
    max_llm_requests: int = DEFAULT_MAX_LLM_REQUESTS

    @classmethod
    def from_settings(cls, settings: Settings) -> "ExecutionLimits":
        return cls(settings.max_run_seconds, settings.max_tool_calls, settings.max_llm_requests)


class ExecutionBudget:
    def __init__(
        self,
        limits: ExecutionLimits | None = None,
        llm_requests: Callable[[], int] = lambda: 0,   # e.g. lambda: client.request_count
        cancel: threading.Event | None = None,          # set() it to stop the run (e.g. UI Stop button)
        clock: Callable[[], float] = time.monotonic,
    ):
        self.limits = limits or ExecutionLimits()
        self._llm_requests = llm_requests
        self._llm_at_start = llm_requests()
        self.cancel = cancel or threading.Event()
        self._clock = clock
        self._started = clock()
        self.tool_calls = 0

    # ---------------------------------------------------------------- usage ----

    def record_tool_call(self) -> None:
        self.tool_calls += 1

    @property
    def llm_requests(self) -> int:
        return self._llm_requests() - self._llm_at_start

    @property
    def elapsed_seconds(self) -> float:
        return self._clock() - self._started

    def remaining_seconds(self) -> float:
        return self.limits.max_seconds - self.elapsed_seconds

    # ---------------------------------------------------------------- checks ----

    def stop_reason(self, needs_tool: bool = False, needs_llm: bool = False) -> str | None:
        """Why the next step must not start, or None if it may start."""
        if self.cancel.is_set():
            return "cancelled by user"
        if self.remaining_seconds() <= 0:
            return f"time limit reached ({self.limits.max_seconds:g}s)"
        if needs_tool and self.tool_calls >= self.limits.max_tool_calls:
            return f"tool call limit reached ({self.limits.max_tool_calls})"
        if needs_llm and self.llm_requests >= self.limits.max_llm_requests:
            return f"Gemini request limit reached ({self.limits.max_llm_requests})"
        return None

    def usage(self) -> dict:
        return {
            "elapsed_seconds": round(self.elapsed_seconds, 1),
            "tool_calls": self.tool_calls,
            "llm_requests": self.llm_requests,
            "limits": {
                "max_seconds": self.limits.max_seconds,
                "max_tool_calls": self.limits.max_tool_calls,
                "max_llm_requests": self.limits.max_llm_requests,
            },
        }
