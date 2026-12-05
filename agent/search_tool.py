"""Web search tool (DDGS).

Backend "auto" (user decision, see config.py) is DDGS metasearch: DuckDuckGo plus other
engines. Every result keeps the URL exactly as the engine returned it, so citations in
the final report always point to real pages. Nothing is ever invented: no results means
a failed ToolResult, never placeholder data.

Errors are reported inside the ToolResult (the Tool contract) with a clear error_type:
  SearchTimeoutError, SearchRateLimitError   -> temporary, worth retrying (Module 9)
  NoResultsError                             -> often temporary too: retry once, then try a
                                                different query (Module 9). Seen live 2026-12-05:
                                                engines answered HTTP 200 with empty/challenge
                                                pages, and the SAME query worked a minute later.
  InvalidQueryError                          -> the query itself is unusable
  SearchServiceError                         -> anything else from the search service

Manual run (project root, venv active; no Gemini calls):
    python -m agent.search_tool "solar energy capacity growth 2025"
"""

import logging
import sys
import time
from collections.abc import Callable
from typing import Any

from ddgs import DDGS
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException

from agent.config import (
    DEFAULT_SEARCH_BACKEND,
    DEFAULT_SEARCH_MAX_RESULTS,
    DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ConfigError,
    Settings,
    load_settings,
)
from agent.models import SearchResult, ToolName, ToolResult
from agent.sanitize import short_text

logger = logging.getLogger(__name__)

MAX_QUERY_CHARS = 300
MAX_TITLE_CHARS = 200
MAX_SNIPPET_CHARS = 500
MIN_SECONDS_BETWEEN_SEARCHES = 1.0  # be polite to search engines (fewer blocks / rate limits)

# Errors where repeating the same query can help. NoResultsError is included because DDGS
# reports "No results found" both for a truly empty result and when engines refused us.
RETRYABLE_SEARCH_ERRORS = {"SearchTimeoutError", "SearchRateLimitError", "NoResultsError"}

DDGSFactory = Callable[[int], Any]  # timeout -> object with .text(query, **kwargs)


def _default_factory(timeout: int) -> DDGS:
    return DDGS(timeout=timeout)


def classify_search_error(exc: Exception) -> tuple[str, str]:
    """Map a DDGS/network exception to (error_type, message)."""
    message = str(exc) or type(exc).__name__
    if isinstance(exc, TimeoutException):
        return "SearchTimeoutError", f"search timed out: {message}"
    if isinstance(exc, RatelimitException):
        return "SearchRateLimitError", f"search engine rate limit: {message}"
    if isinstance(exc, DDGSException) and "no results found" in message.lower():
        # DDGS says this both for a truly empty result and when every engine refused us.
        return "NoResultsError", "no results found (the query may be too narrow, or engines refused the request)"
    if isinstance(exc, DDGSException):
        return "SearchServiceError", f"search service error: {message}"
    return "SearchServiceError", f"{type(exc).__name__}: {message}"


def normalize_results(raw: list[dict], limit: int) -> list[SearchResult]:
    """Keep real http(s) results only, remove duplicate URLs, shorten long text."""
    results: list[SearchResult] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("href") or item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        results.append(SearchResult(
            title=short_text(item.get("title") or url, MAX_TITLE_CHARS),
            url=url,
            snippet=short_text(item.get("body") or "", MAX_SNIPPET_CHARS),
        ))
        if len(results) >= limit:
            break
    return results


class WebSearchTool:
    name = ToolName.WEB_SEARCH

    def __init__(
        self,
        backend: str = DEFAULT_SEARCH_BACKEND,
        max_results: int = DEFAULT_SEARCH_MAX_RESULTS,
        timeout_seconds: int = DEFAULT_SEARCH_TIMEOUT_SECONDS,
        ddgs_factory: DDGSFactory = _default_factory,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.backend = backend
        self.max_results = max_results
        self.timeout_seconds = timeout_seconds
        self._factory = ddgs_factory
        self._sleep = sleep
        self._clock = clock
        self._last_search: float | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> "WebSearchTool":
        return cls(settings.search_backend, settings.search_max_results, settings.search_timeout_seconds)

    def run(self, tool_input: str) -> ToolResult:
        started = self._clock()
        query = " ".join(str(tool_input or "").split())

        def failure(error_type: str, message: str) -> ToolResult:
            return ToolResult(tool=self.name, tool_input=query, success=False, error_type=error_type,
                              error_message=message, duration_seconds=self._clock() - started)

        if not query:
            return failure("InvalidQueryError", "search query is empty")
        if len(query) > MAX_QUERY_CHARS:
            return failure("InvalidQueryError", f"search query is too long ({len(query)} > {MAX_QUERY_CHARS} chars)")

        self._wait_politely()
        try:
            raw = self._factory(self.timeout_seconds).text(
                query, max_results=self.max_results, backend=self.backend
            )
        except Exception as exc:  # DDGS or network problem -> classified failure, never a crash
            error_type, message = classify_search_error(exc)
            logger.warning("Search failed (%s) for query %r", error_type, query)
            return failure(error_type, message)
        finally:
            self._last_search = self._clock()

        results = normalize_results(raw, self.max_results)
        if not results:
            return failure("NoResultsError", "search returned no usable results with a real URL")
        logger.info("Search %r -> %d results (backend=%s)", query, len(results), self.backend)
        return ToolResult(
            tool=self.name, tool_input=query, success=True,
            output=[r.model_dump() for r in results],  # plain dicts: JSON-friendly for trace/report
            duration_seconds=self._clock() - started,
        )

    def _wait_politely(self) -> None:
        if self._last_search is None:
            return
        wait = MIN_SECONDS_BETWEEN_SEARCHES - (self._clock() - self._last_search)
        if wait > 0:
            self._sleep(wait)


# ------------------------------------------------------------ manual run ----

def main() -> int:
    logging.basicConfig(level=logging.INFO, format="[log] %(levelname)s %(message)s", stream=sys.stdout)
    for noisy in ("primp", "ddgs", "httpx", "h2", "hickory_net", "hickory_resolver"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    query = " ".join(sys.argv[1:])
    try:
        tool = WebSearchTool.from_settings(load_settings())  # honours SEARCH_* settings in .env
    except ConfigError:
        tool = WebSearchTool()  # search does not need the Gemini key
    print(f"[search backend: {tool.backend}]")
    result = tool.run(query)
    if not result.success:
        print(f"FAILED [{result.error_type}]: {result.error_message} ({result.duration_seconds:.1f}s)")
        return 1
    print(f"\nQUERY: {result.tool_input}  ({len(result.output)} results, {result.duration_seconds:.1f}s)\n")
    for i, item in enumerate(result.output, start=1):
        print(f"{i}. {item['title']}\n   {item['url']}\n   {item['snippet'][:200]}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
