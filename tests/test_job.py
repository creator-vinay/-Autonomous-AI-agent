"""Module 12 tests: the background job used by the UI (progress events, Stop, errors).

Fake Gemini SDK and fake search: no API calls, no network.
"""

import threading

from test_logging_and_runner import GOAL, PLAN_REPLY, SECRET, fake_client

from agent.job import AgentJob
from agent.models import TaskStatus, ToolName, ToolResult


class GatedSearch:
    """Returns one result per query. If gated, the FIRST call waits until the test releases it."""
    name = ToolName.WEB_SEARCH

    def __init__(self, gated: bool = False):
        self.started = threading.Event()
        self.release = threading.Event()
        if not gated:
            self.release.set()
        self.calls = 0

    def run(self, tool_input):
        self.calls += 1
        if self.calls == 1:
            self.started.set()
            self.release.wait(5)
        slug = tool_input.split()[0]
        return ToolResult(tool=self.name, tool_input=tool_input, success=True,
                          output=[{"title": f"{slug} report", "url": f"https://example.org/{slug}",
                                   "snippet": f"{slug} grew 10% in 2025."}])


def new_job(tmp_path, search, *replies):
    client, settings = fake_client(*(replies or (PLAN_REPLY,)))
    return AgentJob(GOAL, settings, client=client, tools={ToolName.WEB_SEARCH: search}, log_dir=tmp_path)


def test_job_runs_in_the_background_and_collects_events(tmp_path):
    search = GatedSearch(gated=True)
    job = new_job(tmp_path, search).start()
    assert search.started.wait(5)
    assert job.running and not job.done          # the caller (UI) is free while the agent works
    search.release.set()
    assert job.wait(5)

    assert job.error is None and job.result.report.outcome == "complete"
    messages = [e.message for e in job.events()]
    assert messages[0].startswith("Plan created") and messages[-1].startswith("T2 COMPLETED")


def test_stop_ends_the_run_after_the_current_step(tmp_path):
    search = GatedSearch(gated=True)
    job = new_job(tmp_path, search).start()
    assert search.started.wait(5)                # T1 is searching right now
    job.cancel()
    search.release.set()
    assert job.wait(5)

    trace = job.result.trace
    assert job.cancel_requested
    assert [r.status for r in trace.tasks] == [TaskStatus.COMPLETED, TaskStatus.SKIPPED]  # T1 finished its step
    assert trace.stop_reason == "cancelled by user"
    assert job.result.report.outcome == "stopped" and search.calls == 1


def test_planning_error_is_stored_not_raised(tmp_path):
    client, settings = fake_client()
    job = AgentJob("hi", settings, client=client, tools={}, log_dir=tmp_path).start()
    assert job.wait(5)
    assert job.result is None and job.error.startswith("InvalidGoalError: Goal is too short")
    assert client.request_count == 0


def test_unexpected_crash_is_reported_without_the_key(tmp_path, monkeypatch):
    def broken_run(*_args, **_kwargs):
        raise RuntimeError(f"bug while using key={SECRET}")

    monkeypatch.setattr("agent.job.run_agent", broken_run)
    client, settings = fake_client()
    job = AgentJob(GOAL, settings).start()
    assert job.wait(5)
    assert job.error.startswith("RuntimeError: bug while using key=") and SECRET not in job.error


def test_job_keeps_the_plan_as_it_was_before_execution(tmp_path):
    job = new_job(tmp_path, GatedSearch()).start()
    assert job.wait(5)
    assert "[PENDING  ] T1 web_search" in job.plan_text and "[COMPLETED]" not in job.plan_text
