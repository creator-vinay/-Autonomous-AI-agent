"""Module 7 tests: DDGS web search tool.

Unit tests use a fake DDGS object (no network). The live test is marked `integration`
(it uses the internet but NOT the Gemini quota).
"""

import os
from unittest import mock

import pytest
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
from pydantic import ValidationError

from agent.config import ConfigError, Settings, load_settings
from agent.models import SearchResult, ToolName
from agent.orchestrator import default_tools
from agent.search_tool import (
    MAX_SNIPPET_CHARS,
    MIN_SECONDS_BETWEEN_SEARCHES,
    RETRYABLE_SEARCH_ERRORS,
    WebSearchTool,
    classify_search_error,
    normalize_results,
)

RAW = [
    {"title": "  SEIA  report ", "href": "https://seia.org/report", "body": "Solar   grew\n in 2025."},
    {"title": "Duplicate", "href": "https://seia.org/report", "body": "same url again"},
    {"title": "No link", "href": "", "body": "dropped"},
    {"title": "Bad scheme", "href": "javascript:alert(1)", "body": "dropped"},
    {"title": "IRENA", "href": "https://www.irena.org/stats", "body": "x" * 2000},
]


class FakeDDGS:
    def __init__(self, reply=None, error=None):
        self.reply, self.error = reply if reply is not None else RAW, error
        self.calls: list[tuple[str, dict]] = []
        self.timeouts: list[int] = []

    def factory(self, timeout):
        self.timeouts.append(timeout)
        return self

    def text(self, query, **kwargs):
        self.calls.append((query, kwargs))
        if self.error:
            raise self.error
        return self.reply


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.slept: list[float] = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def make_tool(fake, clock=None, **kwargs):
    clock = clock or FakeClock()
    return WebSearchTool(ddgs_factory=fake.factory, sleep=clock.sleep, clock=clock.time, **kwargs)


# ------------------------------------------------------------- success ----


def test_search_returns_clean_real_results():
    fake = FakeDDGS()
    result = make_tool(fake, max_results=5, timeout_seconds=7, backend="auto").run("  solar   growth 2025 ")

    assert result.success and result.tool == ToolName.WEB_SEARCH
    assert result.tool_input == "solar growth 2025"
    assert [r["url"] for r in result.output] == ["https://seia.org/report", "https://www.irena.org/stats"]
    assert result.output[0] == {"title": "SEIA report", "url": "https://seia.org/report", "snippet": "Solar grew in 2025."}
    assert len(result.output[1]["snippet"]) == MAX_SNIPPET_CHARS
    assert fake.calls == [("solar growth 2025", {"max_results": 5, "backend": "auto"})]
    assert fake.timeouts == [7]


def test_results_are_capped_at_max_results():
    raw = [{"title": f"t{i}", "href": f"https://example.org/{i}", "body": ""} for i in range(10)]
    assert len(normalize_results(raw, limit=3)) == 3


def test_search_result_model_rejects_non_http_urls():
    with pytest.raises(ValidationError, match="http"):
        SearchResult(title="x", url="ftp://example.org/file")


# -------------------------------------------------------------- failures ----


@pytest.mark.parametrize(
    "error, expected_type",
    [
        (TimeoutException("timed out after 10s"), "SearchTimeoutError"),
        (RatelimitException("202 Ratelimit"), "SearchRateLimitError"),
        (DDGSException("No results found."), "NoResultsError"),
        (DDGSException("something else"), "SearchServiceError"),
        (OSError("network unreachable"), "SearchServiceError"),
    ],
)
def test_errors_become_classified_failed_results(error, expected_type):
    result = make_tool(FakeDDGS(error=error)).run("solar growth 2025")
    assert result.success is False
    assert result.error_type == expected_type
    assert result.error_message
    assert classify_search_error(error)[0] == expected_type


def test_only_possibly_temporary_errors_are_marked_retryable():
    assert RETRYABLE_SEARCH_ERRORS == {"SearchTimeoutError", "SearchRateLimitError", "NoResultsError"}
    assert "InvalidQueryError" not in RETRYABLE_SEARCH_ERRORS


def test_results_without_real_urls_count_as_no_results():
    fake = FakeDDGS(reply=[{"title": "x", "href": "", "body": "no link"}])
    result = make_tool(fake).run("solar growth 2025")
    assert result.success is False and result.error_type == "NoResultsError"


@pytest.mark.parametrize("query", ["", "   ", None, "x" * 301])
def test_invalid_query_never_reaches_the_search_engine(query):
    fake = FakeDDGS()
    result = make_tool(fake).run(query)
    assert result.error_type == "InvalidQueryError"
    assert fake.calls == []


# ------------------------------------------------------------ politeness ----


def test_back_to_back_searches_wait_a_moment():
    clock = FakeClock()
    tool = make_tool(FakeDDGS(), clock)
    tool.run("first query here")
    clock.now += 0.25
    tool.run("second query here")
    assert clock.slept == [pytest.approx(MIN_SECONDS_BETWEEN_SEARCHES - 0.25)]


def test_no_wait_when_searches_are_far_apart():
    clock = FakeClock()
    tool = make_tool(FakeDDGS(), clock)
    tool.run("first query here")
    clock.now += 5
    tool.run("second query here")
    assert clock.slept == []


# ---------------------------------------------------------------- config ----


@pytest.fixture
def clean_env():
    """load_dotenv writes into os.environ; restore it after the test so nothing leaks."""
    with mock.patch.dict(os.environ, clear=True):
        yield


def test_search_settings_are_read_from_env(tmp_path, clean_env):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=test-key\nSEARCH_BACKEND=duckduckgo\nSEARCH_MAX_RESULTS=3\nSEARCH_TIMEOUT_SECONDS=15\n")
    settings = load_settings(env)
    assert (settings.search_backend, settings.search_max_results, settings.search_timeout_seconds) == ("duckduckgo", 3, 15)
    tool = WebSearchTool.from_settings(settings)
    assert (tool.backend, tool.max_results, tool.timeout_seconds) == ("duckduckgo", 3, 15)


def test_too_many_results_is_rejected(tmp_path, clean_env):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=test-key\nSEARCH_MAX_RESULTS=50\n")
    with pytest.raises(ConfigError, match="<= 10"):
        load_settings(env)


def test_default_search_backend_is_auto():
    assert Settings(gemini_api_key="k").search_backend == "auto"


def test_orchestrator_registers_the_search_tool():
    tools = default_tools(Settings(gemini_api_key="k"))
    assert isinstance(tools[ToolName.WEB_SEARCH], WebSearchTool)


# ------------------------------------------------------------------ live ----


@pytest.mark.integration
def test_live_search_returns_real_urls():
    result = WebSearchTool().run("renewable energy capacity statistics 2025")
    assert result.success, f"{result.error_type}: {result.error_message}"
    assert all(item["url"].startswith(("http://", "https://")) for item in result.output)
