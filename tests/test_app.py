"""Module 12 tests: the Streamlit UI (app.py), run headless with Streamlit's AppTest.

The real app script runs; only Gemini and web search are fakes (no API calls, no network).
The progress box is a fragment that refreshes itself in a browser; in AppTest each run()
draws the page once, so the test can click Stop while the agent is still working.
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest
from test_job import GatedSearch
from test_logging_and_runner import GOAL, PLAN_REPLY, SECRET, fake_client

from agent import runner
from agent.config import ConfigError
from agent.models import TaskStatus, ToolName

APP = Path(__file__).resolve().parent.parent / "app.py"
OUT_OF_SCOPE_REPLY = {
    "analysis": {"objective": "Write a poem", "key_topics": ["poem"], "needs_calculation": False,
                 "in_scope": False, "scope_note": "Creative writing is not a research goal."},
    "plan": None,
}


@pytest.fixture
def make_app(monkeypatch, tmp_path):
    """AppTest of the real app, wired to a fake Gemini client and a fake search tool."""
    def factory(*replies, search=None):
        client, settings = fake_client(*(replies or (PLAN_REPLY,)))
        search = search or GatedSearch()
        monkeypatch.setattr("agent.config.load_settings", lambda *a, **k: settings)
        monkeypatch.setattr("agent.job.run_agent", lambda goal, s, **kw: runner.run_agent(
            goal, s, client=client, tools={ToolName.WEB_SEARCH: search}, log_dir=tmp_path, **kw))
        return AppTest.from_file(str(APP), default_timeout=10), client
    return factory


def click_run(at, goal=GOAL):
    at.text_area(key="goal").input(goal)
    return at.button(key="run").click().run()


def finish(at):
    """Wait for the background run, then draw the page again (a browser does this by itself)."""
    assert at.session_state["job"].wait(5)
    return at.run()


def page_text(at) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.code] + [e.value for e in at.error]
    return "\n".join(str(p) for p in parts)


def test_missing_api_key_shows_setup_help_and_disables_run(monkeypatch):
    def no_key(*_a, **_k):
        raise ConfigError("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key")

    monkeypatch.setattr("agent.config.load_settings", no_key)
    at = AppTest.from_file(str(APP)).run()
    assert not at.exception
    assert "GEMINI_API_KEY is not set" in at.error[0].value
    assert at.button(key="run").disabled


def test_short_goal_is_rejected_before_any_api_call(make_app):
    at, client = make_app()
    click_run(at.run(), "hi")
    assert "Goal is too short" in at.error[0].value
    assert "job" not in at.session_state and client.request_count == 0


def test_run_shows_progress_then_report_with_sources_and_downloads(make_app):
    search = GatedSearch(gated=True)
    at, client = make_app(search=search)
    click_run(at.run())
    assert search.started.wait(5)
    assert at.button(key="run").disabled and not at.button(key="stop").disabled  # while running
    assert len(at.status) == 1
    live = "\n".join(c.value for c in at.code)
    assert "[PENDING  ] T2 web_search" in live            # the whole plan is visible while T1 runs

    search.release.set()
    finish(at)
    assert not at.exception
    assert at.info[0].value.startswith("All planned searches finished, but this plan had no calculation")
    assert [m.value for m in at.metric][0] == "2/2 completed"
    text = page_text(at)
    assert "# Research report" in text and "<https://example.org/solar>" in text
    assert "Plan created" in text                     # live events include the plan (replayed)
    assert at.tabs[1].label == "Plan" and "[PENDING  ] T1 web_search" in text  # plan as made, before acting
    assert len(at.get("download_button")) == 2
    assert SECRET not in text
    assert not at.button(key="run").disabled          # ready for the next goal


def test_stop_button_ends_the_run_after_the_current_step(make_app):
    search = GatedSearch(gated=True)
    at, _ = make_app(search=search)
    click_run(at.run())
    assert search.started.wait(5)                     # T1 is searching

    at.button(key="stop").click().run()
    assert at.session_state["job"].cancel_requested
    assert at.button(key="stop").disabled             # one click is enough
    search.release.set()
    finish(at)

    assert "cancelled by user" in at.warning[0].value
    trace = at.session_state["job"].result.trace
    assert [r.status for r in trace.tasks] == [TaskStatus.COMPLETED, TaskStatus.SKIPPED]


def test_out_of_scope_goal_shows_the_planner_reason(make_app):
    at, _ = make_app(OUT_OF_SCOPE_REPLY)
    click_run(at.run(), "Write a poem about the sea and the moon")
    finish(at)
    message = at.error[0].value
    assert message.startswith("The agent could not run this goal. GoalOutOfScopeError")
    assert "Creative writing is not a research goal" in message


def test_sidebar_limits_reach_the_agent(make_app):
    at, _ = make_app()
    at.run()
    at.number_input(key="max_tool_calls").set_value(1)
    click_run(at)
    finish(at)
    assert "tool call limit reached (1)" in at.warning[0].value   # T1 used the only allowed call
    assert at.session_state["job"].settings.max_tool_calls == 1


def test_new_run_clears_the_previous_result(make_app):
    """Live UI run: after a finished run, 'hi' showed its error ABOVE the old report."""
    at, _ = make_app()
    click_run(at.run())
    finish(at)
    assert at.info                                      # first run's result is shown

    click_run(at, "hi")
    assert "Goal is too short" in at.error[0].value
    assert not at.info and not at.get("download_button")      # old report is gone
    assert "# Research report" not in page_text(at)


PLAN_WITH_ANALYSIS = {
    "analysis": PLAN_REPLY["analysis"],
    "plan": {"goal": GOAL, "tasks": PLAN_REPLY["plan"]["tasks"] + [
        {"id": "T3", "description": "Compare solar and wind growth", "tool": "none", "tool_input": None,
         "expected_output": "A short comparison", "depends_on": ["T1", "T2"]}]},
}


def test_plan_with_an_answer_step_shows_success_and_the_answer(make_app):
    at, _ = make_app(PLAN_WITH_ANALYSIS, "Solar grew 10% in 2025 (https://example.org/solar).")
    click_run(at.run())
    finish(at)
    assert at.success[0].value == "Every planned task finished."
    assert "*Written by Gemini using only the results of T1, T2.*" in page_text(at)


def test_demo_checkbox_injects_a_labelled_failure_and_the_agent_recovers(make_app, monkeypatch):
    monkeypatch.setattr("agent.orchestrator.time.sleep", lambda _s: None)  # skip the 2 s retry wait
    at, _ = make_app()
    at.run()
    at.checkbox(key="inject_failure").check()
    click_run(at)
    finish(at)
    text = page_text(at)
    assert "\\[INDUCED\\] simulated search timeout" in text   # shown in the report's recovery steps
    assert "failure caused ON PURPOSE" in text
    assert at.session_state["job"].result.trace.recovery_events[0].succeeded
