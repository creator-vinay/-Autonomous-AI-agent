"""Module 11 tests: evidence-based report (Markdown + JSON). No API calls, no network.

Traces are built by hand. The SEIA titles, URLs and quotes are copied from the live run in
docs/transcripts/development/ so the test data looks like the real thing; the snippets around the quotes
are shortened test data.
"""

import json

import pytest

from agent.models import ExecutionPlan, GoalAnalysis, RecoveryAction, RecoveryEvent, ToolName, ToolResult
from agent.planner import PlanningResult
from agent.report import Report, build_report, numbers_in, render_markdown, save_report, unverified_numbers
from agent.trace import ExecutionTrace, render_trace

GOAL = "Compare US solar installations in 2025 with 2024 and calculate the percentage change"
FAKE_KEY = "AIza" + "q" * 35
URL_2024 = "https://seia.org/research-resources/solar-market-insight-report-2024-year-in-review/"
URL_2025 = "https://seia.org/research-resources/solar-market-insight-report-2025-year-in-review/"
QUOTE_2024 = "The US solar industry installed nearly 50 (49.99) GWdc of capacity in 2024"
QUOTE_2025 = "The United States adds 43 GW of new solar capacity in 2025"

HITS_2024 = [
    {"title": "Solar Market Insight Report 2024 Year in Review", "url": URL_2024,
     "snippet": f"{QUOTE_2024}, the largest year on record."},
    {"title": "Solar power in the United States - Wikipedia", "url": "https://en.wikipedia.org/wiki/Solar_power_in_the_United_States",
     "snippet": "Solar power includes utility-scale solar power plants and rooftop panels."},
]
HITS_2025 = [
    {"title": "Solar Market Insight Report 2025 Year in Review", "url": URL_2025,
     "snippet": f"{QUOTE_2025}, a 14% decline from 2024."},
]
CALC_OUTPUT = {
    "result": -13.9828, "expression": "(43.0 - 49.99) / 49.99 * 100",
    "formula": "(solar_2025_gw - solar_2024_gw) / solar_2024_gw * 100", "corrections": 0,
    "figures": [
        {"name": "solar_2024_gw", "value": 49.99, "quote": QUOTE_2024, "source_task": "T1", "url": URL_2024,
         "title": HITS_2024[0]["title"]},
        {"name": "solar_2025_gw", "value": 43.0, "quote": QUOTE_2025, "source_task": "T2", "url": URL_2025,
         "title": HITS_2025[0]["title"]},
    ],
}


def make_trace(with_analysis=False) -> ExecutionTrace:
    tasks = [
        {"id": "T1", "description": "Search US solar installations 2024", "tool": "web_search",
         "tool_input": "US solar installations total capacity 2024", "expected_output": "2024 figures"},
        {"id": "T2", "description": "Search US solar installations 2025", "tool": "web_search",
         "tool_input": "US solar installations total capacity 2025", "expected_output": "2025 figures"},
        {"id": "T3", "description": "Calculate the percentage change", "tool": "calculator",
         "expected_output": "A percentage", "depends_on": ["T1", "T2"]},
    ]
    if with_analysis:
        tasks.append({"id": "T4", "description": "Summarise the comparison", "tool": "none",
                      "expected_output": "A short summary", "depends_on": ["T1", "T2", "T3"]})
    plan = ExecutionPlan.model_validate({"goal": GOAL, "tasks": tasks})
    analysis = GoalAnalysis(objective=GOAL, key_topics=["US solar 2024", "US solar 2025"],
                            needs_calculation=True, in_scope=True)
    return ExecutionTrace.from_planning(
        PlanningResult(goal=GOAL, analysis=analysis, plan=plan, model_version="gemini-test", corrections=0)
    )


def succeed(trace, task_id, output, tool=ToolName.WEB_SEARCH, tool_input="q", summary="done"):
    trace.start(task_id)
    trace.add_tool_result(task_id, ToolResult(tool=tool, tool_input=tool_input, success=True, output=output,
                                              duration_seconds=1.0))
    trace.complete(task_id, summary)


def search_failure(query, error_type="NoResultsError"):
    return ToolResult(tool=ToolName.WEB_SEARCH, tool_input=query, success=False, error_type=error_type,
                      error_message="no results found")


def full_run(with_analysis=False, analysis_text="") -> ExecutionTrace:
    trace = make_trace(with_analysis)
    succeed(trace, "T1", HITS_2024, tool_input="US solar installations total capacity 2024")
    succeed(trace, "T2", HITS_2025, tool_input="US solar installations total capacity 2025")
    succeed(trace, "T3", CALC_OUTPUT, tool=ToolName.CALCULATOR, tool_input=CALC_OUTPUT["expression"])
    if with_analysis:
        succeed(trace, "T4", analysis_text, tool=ToolName.NONE, tool_input="Summarise the comparison")
    return trace


# ---------------------------------------------------------- complete run ----


def test_complete_run_cites_every_figure_with_its_real_source():
    report = build_report(full_run(), "run12345", usage={"elapsed_seconds": 24.5, "tool_calls": 4,
                                                          "llm_requests": 3, "limits": {}})
    assert report.outcome == "complete"
    calc = report.calculations[0]
    assert calc.result == pytest.approx(-13.9828)
    by_id = {s.id: s for s in report.sources}
    for figure in calc.figures:
        source = by_id[figure.source_id]
        assert source.url in (URL_2024, URL_2025) and source.used_in_answer
        assert figure.quote in (QUOTE_2024, QUOTE_2025)
    wikipedia = next(s for s in report.sources if "wikipedia" in s.url)
    assert not wikipedia.used_in_answer  # listed as evidence, but no figure came from it

    md = render_markdown(report)
    assert "**Result: -13.9828**" in md and "`(43.0 - 49.99) / 49.99 * 100`" in md
    assert f'"{QUOTE_2025}" [3]' in md                       # sources numbered in plan order
    assert f"- [1] Solar Market Insight Report 2024 Year in Review. <{URL_2024}>" in md
    assert "used in the answer" in md and "GWdc vs GW" in md  # unit caveat shown for calculations
    assert "- Every planned task completed." in md
    assert "3 Gemini requests" in md and "no extra LLM call" in md


def test_same_url_from_two_searches_is_one_source():
    trace = make_trace()
    succeed(trace, "T1", HITS_2024)
    succeed(trace, "T2", HITS_2024[:1])
    report = build_report(trace, "r1")
    assert len(report.sources) == 2
    assert report.sources[0].found_by == ["T1", "T2"]
    assert report.searches[1].results[0].source_id == report.sources[0].id


# ------------------------------------------------------------------- gaps ----


def test_recovered_search_shows_revised_query_and_recovery():
    trace = make_trace()
    trace.start("T1")
    trace.add_tool_result("T1", search_failure("US solar installations total capacity 2024"))
    trace.recover("T1", RecoveryEvent(task_id="T1", attempt=1, error_type="NoResultsError", error_message="none",
                                      action=RecoveryAction.REVISE_INPUT, action_detail="new query: 'US solar 2024'"))
    trace.start("T1")
    trace.add_tool_result("T1", ToolResult(tool=ToolName.WEB_SEARCH, tool_input="US solar 2024", success=True,
                                           output=HITS_2024))
    trace.complete("T1", "2 result(s)")

    report = build_report(trace, "r1")
    assert report.searches[0].query == "US solar 2024"
    assert report.searches[0].planned_query == "US solar installations total capacity 2024"
    md = render_markdown(report)
    assert 'Query: "US solar 2024" (revised from "US solar installations total capacity 2024")' in md
    assert "T1 attempt 1: NoResultsError (none) -> revise_input" in md and ", recovered" in md
    assert "ON PURPOSE" not in md                      # a real failure is not called induced


def test_failed_skipped_and_partial_evidence_are_listed():
    trace = make_trace()
    trace.start("T1")
    trace.add_tool_result("T1", search_failure("US solar installations total capacity 2024"))
    trace.fail("T1", "NoResultsError: no results found")
    succeed(trace, "T2", HITS_2025)
    trace.note("T3", "continues with partial evidence: T1 did not complete")
    trace.start("T3")
    trace.skip("T3", "MissingDataError: figures not found in the evidence: no 2024 figure")

    report = build_report(trace, "r1")
    assert report.outcome == "partial"
    assert [(g.task_id, g.kind) for g in report.gaps] == [
        ("T1", "failed"), ("T3", "skipped"), ("T3", "partial_evidence")]
    md = render_markdown(report)
    assert "No calculation or analysis result was produced" in md
    assert "- T1 (failed): NoResultsError: no results found" in md
    assert "- T3 (partial evidence): continues with partial evidence: T1 did not complete" in md
    assert "GWdc" not in md  # unit caveat only when a calculation was made


def test_stopped_run_and_run_without_results():
    trace = make_trace()
    trace.stop("time limit reached (300s)")
    report = build_report(trace, "r1")
    assert report.outcome == "stopped" and report.gaps[0].kind == "stopped"
    assert "Stopped early: time limit reached (300s)" in render_markdown(report)
    assert "No search task completed." in render_markdown(report)

    trace = make_trace()
    trace.skip("T1", "x")
    trace.skip("T2", "x")
    trace.skip("T3", "x")
    assert build_report(trace, "r2").outcome == "no_results"


# -------------------------------------------------------- analysis checks ----


def test_analysis_numbers_and_links_are_checked_against_the_evidence():
    text = (f"US solar additions fell from 49.99 GWdc in 2024 ({URL_2024}) to 43 GW in 2025 "
            f"({URL_2025}), a change of -13.98%. Wind added 99 GW (https://made-up.example/wind).")
    report = build_report(full_run(with_analysis=True, analysis_text=text), "r1")
    analysis = report.analyses[0]
    assert analysis.based_on == ["T1", "T2", "T3"]
    assert analysis.cited_source_ids == [1, 3]
    assert analysis.unverified_numbers == ["99"]               # 49.99, 2024, 43, 13.98 are in the evidence
    assert analysis.unverified_links == ["https://made-up.example/wind"]
    md = render_markdown(report)
    assert "*Written by Gemini using only the results of T1, T2, T3.*" in md
    assert "**Check:** numbers not found in the evidence: 99" in md
    assert "<https://made-up.example/wind>" in md and "Analysis text is written by Gemini" in md


@pytest.mark.parametrize(
    "text, known, flagged",
    [
        ("installed 1,088 MW", {1088.0}, []),
        ("fell 13.98%", {13.9828}, []),     # written with decimals: rounding allowed
        ("fell 14%", {13.9828}, ["14"]),    # whole number: must match exactly
        ("tasks T1 and v2.5", set(), []),   # parts of words are not figures
        ("see https://x.org/2024/5", set(), []),
        ("7 and 7 again", set(), ["7"]),    # each token once
    ],
)
def test_unverified_numbers(text, known, flagged):
    assert unverified_numbers(text, known) == flagged


def test_numbers_in_ignores_links():
    assert numbers_in("grew 14% to 1,088 MW (https://a.org/2024)") == ["14", "1,088"]


# ------------------------------------------------------ safety and export ----


def test_web_text_is_escaped_and_secrets_never_reach_the_report():
    trace = make_trace()
    evil = [{"title": "*bold* [click](javascript:alert(1))", "url": "https://evil.example/p",
             "snippet": f"# Big heading\n<script>alert(1)</script> | key={FAKE_KEY} leaked {FAKE_KEY}"}]
    succeed(trace, "T1", evil)
    report = build_report(trace, "r1")
    md, js = render_markdown(report), report.model_dump_json()

    assert FAKE_KEY not in md and FAKE_KEY not in js
    assert "<script>" not in md and "\\<script\\>" in md
    assert "\\[click\\]" in md and "\\*bold\\*" in md
    assert not any(line.startswith("# Big") for line in md.splitlines())


def test_json_export_round_trips(tmp_path):
    report = build_report(full_run(), "run12345", log_file=tmp_path / "run-x-run12345.jsonl")
    data = json.loads(report.model_dump_json())
    assert data["schema_version"] == 1 and data["log_file"] == "run-x-run12345.jsonl"  # no folder path
    assert data["calculations"][0]["figures"][0]["quote"] == QUOTE_2024
    assert Report.model_validate(data) == report


def test_save_report_writes_markdown_and_json(tmp_path):
    report = build_report(full_run(), "run12345")
    md_path, json_path = save_report(report, tmp_path / "reports")
    assert md_path.name.startswith("report-") and md_path.name.endswith("-run12345.md")
    assert json_path.with_suffix(".md") == md_path
    assert md_path.read_text().startswith("# Research report")
    assert json.loads(json_path.read_text())["run_id"] == "run12345"


def test_long_reason_is_complete_in_the_report_but_short_in_the_terminal():
    """Live run: Gemini's MissingDataError explanation was cut at 300 characters in the report."""
    reason = "MissingDataError: figures not found in the evidence: " + "the 2024 figure is approximate. " * 15
    trace = make_trace()
    succeed(trace, "T1", HITS_2024)
    succeed(trace, "T2", HITS_2025)
    trace.start("T3")
    trace.skip("T3", reason)
    md = render_markdown(build_report(trace, "r1"))
    assert reason.strip() in md                                   # full reason in the report
    assert "reason  : " + reason[:100] in render_trace(trace)
    assert reason.strip() not in render_trace(trace)              # shortened on the terminal


def test_search_only_plan_says_why_there_is_no_answer():
    """Live UI run 'What is the date today': the plan had only a search, so no written answer."""
    trace = make_trace()
    trace.tasks = trace.tasks[:2]                        # a plan with searches only
    succeed(trace, "T1", HITS_2024)
    succeed(trace, "T2", HITS_2025)
    md = render_markdown(build_report(trace, "r1"))
    assert "The plan for this goal had no calculation or analysis step" in md
    assert "No calculation or analysis result was produced" not in md


def test_induced_failure_is_labelled_in_the_report():
    trace = make_trace()
    trace.start("T1")
    trace.add_tool_result("T1", search_failure("q", "SearchTimeoutError"))
    trace.recover("T1", RecoveryEvent(task_id="T1", attempt=1, error_type="SearchTimeoutError",
                                      error_message="[INDUCED] simulated search timeout (fault-injection demo)",
                                      action=RecoveryAction.RETRY_SAME, action_detail="same query after 2s"))
    trace.start("T1")
    trace.add_tool_result("T1", ToolResult(tool=ToolName.WEB_SEARCH, tool_input="q", success=True, output=HITS_2024))
    trace.complete("T1", "2 result(s)")
    md = render_markdown(build_report(trace, "r1"))
    assert "SearchTimeoutError (\\[INDUCED\\] simulated search timeout (fault-injection demo)) -> retry_same" in md
    assert "failure caused ON PURPOSE (fault injection, marked [INDUCED])" in md  # our own text: not escaped
