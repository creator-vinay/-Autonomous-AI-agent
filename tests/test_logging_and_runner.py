"""Module 10 tests: JSON run logs, secret redaction, log pruning, and the runner.

A fake Gemini SDK and fake tools: no API calls, no network.
"""

import json
import logging
import os
import time
from types import SimpleNamespace
from unittest import mock

import httpx2
import pytest

from agent.config import Settings
from agent.llm_client import GeminiClient
from agent.logging_setup import RedactingFilter, prune_old_logs, run_log_file
from agent.models import TaskStatus, ToolName, ToolResult
from agent.planner import InvalidGoalError
from agent.runner import main, run_agent, run_and_print
from agent.sanitize import REDACTED

SECRET = "my-test-api-key-123456789"           # the configured key value
KEY_SHAPED = "AIza" + "z" * 35                  # anything shaped like a Google key
GOAL = "Compare solar and wind energy growth in 2025"

PLAN_REPLY = {
    "analysis": {"objective": GOAL, "key_topics": ["solar", "wind"], "needs_calculation": False,
                 "in_scope": True, "scope_note": None},
    "plan": {"goal": GOAL, "tasks": [
        {"id": "T1", "description": "Search solar growth", "tool": "web_search",
         "tool_input": "solar energy growth 2025", "expected_output": "Solar results", "depends_on": []},
        {"id": "T2", "description": "Search wind growth", "tool": "web_search",
         "tool_input": "wind energy growth 2025", "expected_output": "Wind results", "depends_on": []},
    ]},
}


def read_log(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def fake_client(*replies, settings=None):
    sdk = mock.MagicMock()
    sdk.models.generate_content.side_effect = [
        SimpleNamespace(text=json.dumps(r), model_version="gemini-test") for r in replies
    ]
    settings = settings or Settings(gemini_api_key=SECRET, gemini_model="gemini-test")
    return GeminiClient(settings, sdk_client=sdk, sleep=lambda _: None), settings


class LeakySearch:
    """Fails for the wind query with an error that contains the API key (must never be logged)."""
    name = ToolName.WEB_SEARCH

    def run(self, tool_input):
        if "wind" in tool_input:
            return ToolResult(tool=self.name, tool_input=tool_input, success=False, error_type="SearchServiceError",
                              error_message=f"proxy rejected key={SECRET} and {KEY_SHAPED}")
        return ToolResult(tool=self.name, tool_input=tool_input, success=True,
                          output=[{"title": "t", "url": "https://example.org/s", "snippet": "s"}])


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    monkeypatch.setattr("agent.orchestrator.time.sleep", lambda _: None)


# -------------------------------------------------------------- redaction ----


def test_redacting_filter_removes_exact_secret_and_key_patterns():
    f = RedactingFilter([SECRET])
    record = logging.LogRecord("agent.x", logging.INFO, __file__, 1, "key %s and %s", (SECRET, KEY_SHAPED), None)
    f.filter(record)
    assert record.getMessage() == f"key {REDACTED} and {REDACTED}"


def test_short_secrets_are_ignored_to_avoid_redacting_normal_words():
    assert RedactingFilter(["abc"]).clean("abcdef") == "abcdef"


# ---------------------------------------------------------------- log file ----


def test_run_log_file_writes_json_lines_and_detaches(tmp_path):
    log = logging.getLogger("agent.test_module")
    with run_log_file("abc123", secrets=[SECRET], log_dir=tmp_path) as path:
        log.info("hello %s", SECRET, extra={"ctx_event": "demo", "ctx_goal": f"goal with {SECRET}"})
    log.info("after the run")  # must NOT reach the file

    entries = read_log(path)
    assert path.name.startswith("run-") and path.name.endswith("-abc123.jsonl")
    assert len(entries) == 1
    entry = entries[0]
    assert entry["message"] == f"hello {REDACTED}" and entry["event"] == "demo"
    assert entry["goal"] == f"goal with {REDACTED}"
    assert {"time", "level", "logger"} <= entry.keys()
    assert SECRET not in path.read_text()


def test_old_logs_are_pruned(tmp_path):
    for i in range(5):
        f = tmp_path / f"run-2026-{i}.jsonl"
        f.write_text("{}")
        os.utime(f, (time.time() + i, time.time() + i))  # i = newer
    assert prune_old_logs(tmp_path, keep=2) == 3
    assert sorted(p.name for p in tmp_path.iterdir()) == ["run-2026-3.jsonl", "run-2026-4.jsonl"]


# -------------------------------------------------------------- the runner ----


def test_run_agent_end_to_end_with_logs_and_no_secret(tmp_path):
    client, settings = fake_client(PLAN_REPLY)
    events = []
    result = run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: LeakySearch()},
                       on_event=events.append, log_dir=tmp_path)

    trace = result.trace
    assert [r.status for r in trace.tasks] == [TaskStatus.COMPLETED, TaskStatus.FAILED]
    assert trace.record("T2").attempts == 3                       # recovery ran
    assert result.usage["tool_calls"] == 4 and result.usage["llm_requests"] == 1
    assert any(e.message.startswith("T1 COMPLETED") for e in events)

    text = result.log_file.read_text()
    assert SECRET not in text and KEY_SHAPED not in text
    entries = read_log(result.log_file)
    kinds = [e.get("event") for e in entries]
    assert kinds[0] == "run_started" and kinds[-1] == "run_finished"
    assert "recovery" in kinds and "status" in kinds
    assert entries[0]["goal"] == GOAL and entries[0]["limits"]["max_llm_requests"] == 15
    assert entries[-1]["statuses"] == {"T1": "completed", "T2": "failed"}
    assert any(e["logger"] == "agent.llm_client" for e in entries)  # Gemini calls are logged too


def test_run_agent_builds_report_and_saves_it_only_when_asked(tmp_path):
    client, settings = fake_client(PLAN_REPLY)
    result = run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: LeakySearch()}, log_dir=tmp_path)
    assert result.report.outcome == "partial" and result.report_files is None
    assert not list(tmp_path.glob("report-*"))  # nothing written without report_dir

    client, settings = fake_client(PLAN_REPLY)
    result = run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: LeakySearch()},
                       log_dir=tmp_path, report_dir=tmp_path / "reports")
    md_path, json_path = result.report_files
    text = md_path.read_text() + json_path.read_text()
    assert result.run_id in md_path.name and "## Sources" in text
    assert SECRET not in text and KEY_SHAPED not in text      # the leaky error message is cleaned
    finished = read_log(result.log_file)[-1]
    assert finished["outcome"] == "partial" and finished["report"] == [md_path.name, json_path.name]


def test_planning_failure_is_logged_and_raised(tmp_path):
    client, settings = fake_client()
    with pytest.raises(InvalidGoalError):
        run_agent("hi", settings, client, tools={}, log_dir=tmp_path)
    [log_file] = tmp_path.glob("run-*.jsonl")
    assert read_log(log_file)[-1]["event"] == "run_failed"


def test_llm_limit_counts_planning_requests(tmp_path):
    analysis_task = {"id": "T3", "description": "Compare the two searches", "tool": "none",
                     "expected_output": "Comparison", "depends_on": ["T1"]}
    reply = {**PLAN_REPLY, "plan": {**PLAN_REPLY["plan"], "tasks": PLAN_REPLY["plan"]["tasks"][:1] + [analysis_task]}}
    settings = Settings(gemini_api_key=SECRET, gemini_model="gemini-test", max_llm_requests=1)
    client, _ = fake_client(reply, settings=settings)
    result = run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: LeakySearch()}, log_dir=tmp_path)
    assert result.trace.record("T1").status == TaskStatus.COMPLETED            # search: no LLM needed
    assert result.trace.record("T3").status == TaskStatus.SKIPPED              # planning used the 1 request
    assert result.stop_reason == "Gemini request limit reached (1)"


def test_client_counts_every_request_including_retries():
    sdk = mock.MagicMock()
    sdk.models.generate_content.side_effect = [httpx2.ReadTimeout("slow"), SimpleNamespace(text="ok", model_version="m")]
    client = GeminiClient(Settings(gemini_api_key=SECRET), sdk_client=sdk, sleep=lambda _: None)
    client.generate_text("hello there")
    assert client.request_count == 2


def test_runner_logger_is_inside_the_agent_tree():
    """Regression: with `python -m agent.runner`, __name__ is "__main__" and logs were lost."""
    import agent.runner
    assert agent.runner.logger.name.startswith("agent.")
    assert agent.runner.trace_logger.name.startswith("agent.")



# ------------------------------------------------- plan before acting, demo flag ----


class OkSearch:
    name = ToolName.WEB_SEARCH

    def run(self, tool_input):
        return ToolResult(tool=self.name, tool_input=tool_input, success=True,
                          output=[{"title": "t", "url": f"https://example.org/{tool_input.split()[0]}", "snippet": "s"}])


def test_plan_is_shown_before_any_task_runs(tmp_path):
    seen = []
    client, settings = fake_client(PLAN_REPLY)
    run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: OkSearch()}, log_dir=tmp_path,
              on_plan=lambda trace: seen.append([r.status for r in trace.tasks]))
    assert seen == [[TaskStatus.PENDING, TaskStatus.PENDING]]


def test_broken_plan_display_does_not_stop_the_agent(tmp_path):
    client, settings = fake_client(PLAN_REPLY)
    result = run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: OkSearch()}, log_dir=tmp_path,
                       on_plan=lambda _trace: 1 / 0)
    assert result.report.outcome == "complete"


def test_inject_failure_makes_the_first_search_fail_and_the_agent_recover(tmp_path):
    client, settings = fake_client(PLAN_REPLY)
    result = run_agent(GOAL, settings, client, tools={ToolName.WEB_SEARCH: OkSearch()}, log_dir=tmp_path,
                       inject_failure=True)
    event = result.trace.recovery_events[0]
    assert event.task_id == "T1" and event.error_message.startswith("[INDUCED]") and event.succeeded
    assert result.report.outcome == "complete"
    assert read_log(result.log_file)[0]["induced_failure"] is True


def test_cli_output_shows_the_plan_before_execution(tmp_path):
    lines = []
    client, settings = fake_client(PLAN_REPLY)
    result = run_and_print(GOAL, settings, inject_failure=True, write=lines.append, report_dir=tmp_path / "reports",
                           client=client, tools={ToolName.WEB_SEARCH: OkSearch()}, log_dir=tmp_path)
    text = "\n".join(lines)
    assert result is not None
    plan_at, first_step = text.index("PLAN (made before execution)"), text.index("[live] T1 RUNNING")
    assert plan_at < first_step and text.index("[PENDING  ] T1 web_search") < first_step
    assert text.startswith("NOTE: --inject-failure") and "[INDUCED]" in text
    assert "OUTCOME    : complete" in text and "REPORT     : reports/report-" in text
    assert str(tmp_path) not in text                        # no full paths (they show the user's folders)


def test_cli_without_a_goal_shows_usage(capsys):
    with pytest.raises(SystemExit):
        main([])
    assert "usage: python -m agent.runner" in capsys.readouterr().err
