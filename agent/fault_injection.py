"""Fault injection: make a real tool fail on purpose, to demonstrate recovery.

The injected failures are clearly labelled "[INDUCED]" in the error message, so a trace
or report can never present them as real-world errors. After the planned failures,
every call goes to the real tool.
"""

import time

from agent.models import ToolName, ToolResult

INDUCED_SEARCH_FAILURE = ("SearchTimeoutError", "simulated search timeout (fault-injection demo)")


class FaultInjectingTool:
    def __init__(self, inner, failures: list[tuple[str, str]]):
        """failures: (error_type, message) for the first calls, in order."""
        self.inner = inner
        self.name = inner.name
        self._planned = list(failures)
        self.injected = 0

    def run(self, tool_input: str) -> ToolResult:
        if self._planned:
            started = time.monotonic()
            error_type, message = self._planned.pop(0)
            self.injected += 1
            return ToolResult(tool=self.name, tool_input=tool_input, success=False, error_type=error_type,
                              error_message=f"[INDUCED] {message}", duration_seconds=time.monotonic() - started)
        return self.inner.run(tool_input)


def with_induced_search_failure(tools: dict) -> dict:
    """Copy of `tools` whose web search fails ONCE on purpose (then works normally).

    Used by `python -m agent.runner --inject-failure` and the UI's demo checkbox to show
    recovery on demand. The failure is labelled [INDUCED] everywhere it appears.
    """
    tools = dict(tools)
    if ToolName.WEB_SEARCH in tools:
        tools[ToolName.WEB_SEARCH] = FaultInjectingTool(tools[ToolName.WEB_SEARCH], [INDUCED_SEARCH_FAILURE])
    return tools
