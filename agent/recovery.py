"""Error recovery policy: decide what to do after a task attempt fails.

The decision depends on WHAT failed, not just THAT it failed:
  - temporary search problems        -> wait and retry the same query (2s, then 4s)
  - "no results" twice / bad query   -> revise the query (deterministic, no LLM call)
  - an unexpected tool crash         -> retry once
  - math errors, missing data, missing tools, LLM errors -> no retry (it would not help;
    LLM calls already retry inside GeminiClient)
Every task gets at most MAX_ATTEMPTS attempts, so recovery always ends.
The orchestrator records each decision in the trace as a RecoveryEvent.
"""

import re
from dataclasses import dataclass

from agent.models import RecoveryAction, Task, ToolName, ToolResult
from agent.planner import GENERIC_WORDS
from agent.search_tool import MAX_QUERY_CHARS, RETRYABLE_SEARCH_ERRORS

MAX_ATTEMPTS = 3
BASE_DELAY_SECONDS = 2.0
MAX_REVISED_QUERY_WORDS = 6

# Retrying these cannot change the outcome.
NOT_RECOVERABLE = {
    "ToolNotAvailableError", "MissingInputError", "MissingDataError",
    "InvalidExpressionError", "MathError",
}
STOP_WORDS = {
    "a", "an", "and", "are", "as", "at", "by", "for", "from", "how", "in", "is", "of", "on",
    "or", "the", "to", "vs", "what", "which", "with",
}


@dataclass
class RecoveryDecision:
    action: RecoveryAction
    detail: str
    delay_seconds: float = 0.0
    new_input: str | None = None  # only for REVISE_INPUT


def simplify_query(query: str) -> str | None:
    """Shorter, more general query: drop generic/stop words, keep at most 6 words.

    'latest solar energy capacity growth 2025 statistics' -> 'solar energy capacity growth 2025'
    Returns None if no different query can be made.
    """
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]*", query or "")
    kept = [w for w in words if w.lower() not in GENERIC_WORDS and w.lower() not in STOP_WORDS]
    revised = " ".join(kept[:MAX_REVISED_QUERY_WORDS])
    if not revised or revised.lower() == " ".join(words).lower():
        if len(words) <= 3:
            return None
        revised = " ".join(words[:-1][:MAX_REVISED_QUERY_WORDS])  # drop the most specific last word
    revised = revised[:MAX_QUERY_CHARS].strip()
    return revised if revised and revised.lower() != (query or "").strip().lower() else None


def _backoff(attempt: int) -> float:
    return BASE_DELAY_SECONDS * 2 ** (attempt - 1)  # attempt 1 -> 2s, attempt 2 -> 4s


class RecoveryPolicy:
    def __init__(self, max_attempts: int = MAX_ATTEMPTS):
        self.max_attempts = max_attempts

    def decide(self, task: Task, result: ToolResult, attempt: int) -> RecoveryDecision | None:
        """Decision after `attempt` failed, or None to give up."""
        if attempt >= self.max_attempts:
            return None
        error = result.error_type or "UnknownError"
        if task.tool == ToolName.WEB_SEARCH:
            return self._search_decision(error, result.tool_input, attempt)
        if error in NOT_RECOVERABLE or error.startswith("LLM"):
            return None
        if attempt == 1:  # an unexpected crash (bug or glitch): one more try
            return RecoveryDecision(RecoveryAction.RETRY_SAME, f"unexpected {error}; trying once more")
        return None

    def _search_decision(self, error: str, query: str, attempt: int) -> RecoveryDecision | None:
        if error == "InvalidQueryError" or (error == "NoResultsError" and attempt >= 2):
            revised = simplify_query(query)
            if revised is None:
                return None
            delay = 0.0 if error == "InvalidQueryError" else _backoff(attempt)
            return RecoveryDecision(RecoveryAction.REVISE_INPUT, f"new query: {revised!r}", delay, revised)
        if error in RETRYABLE_SEARCH_ERRORS or error == "SearchServiceError":
            delay = _backoff(attempt)
            return RecoveryDecision(RecoveryAction.RETRY_SAME, f"same query after {delay:g}s", delay)
        return None
