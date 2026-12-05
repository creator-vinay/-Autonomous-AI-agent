"""Module 12: live end-to-end test. Real Gemini + real web search, the whole agent.

Marked `integration`, so it runs ONLY with:  pytest -m integration -k end_to_end
Costs about 3-5 Gemini requests (free tier: ~20/day per model). Search results change from
run to run, so the test checks the agent's GUARANTEES, not one particular answer:
  - the run always ends with every task finished and a report,
  - every source is a URL the search really returned,
  - every calculated figure's quote is really in its source's snippet,
  - the API key appears in no output (report, trace, log),
  - the run stayed inside its limits.
"""

import pytest

from agent.config import ConfigError, load_settings
from agent.models import ToolName
from agent.report import render_markdown
from agent.runner import run_agent

GOAL = "Compare US solar installations in 2025 with 2024 and calculate the percentage change"


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


@pytest.mark.integration
def test_end_to_end_live_run(tmp_path):
    try:
        settings = load_settings()
    except ConfigError:
        pytest.skip("GEMINI_API_KEY not configured")

    result = run_agent(GOAL, settings, log_dir=tmp_path / "logs", report_dir=tmp_path / "reports")
    trace, report = result.trace, result.report

    assert trace.is_finished
    print("\n" + render_markdown(report))  # visible with -s; useful as a transcript

    returned = {}  # url -> search hits that contained it
    for rec in trace.tasks:
        for tool_result in rec.tool_results:
            if tool_result.success and tool_result.tool == ToolName.WEB_SEARCH:
                for hit in tool_result.output:
                    returned.setdefault(hit["url"], []).append(hit)
    assert all(source.url in returned for source in report.sources)

    sources = {s.id: s for s in report.sources}
    for calc in report.calculations:
        for figure in calc.figures:
            hits = returned[sources[figure.source_id].url]
            assert any(_normalize(figure.quote) in _normalize(f"{h['title']} {h['snippet']}") for h in hits)

    usage = result.usage
    assert usage["llm_requests"] <= settings.max_llm_requests + 2   # one step may overshoot slightly
    assert usage["tool_calls"] <= settings.max_tool_calls

    outputs = [path.read_text() for path in result.report_files] + [result.log_file.read_text(),
                                                                    trace.model_dump_json()]
    leaked = any(settings.gemini_api_key in text for text in outputs)
    assert leaked is False, "API key found in an output"  # never print the key itself
