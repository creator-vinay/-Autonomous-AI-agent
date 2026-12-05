"""Test of scripts/record_transcripts.py with a fake Gemini client and fake search (no API calls)."""

import importlib.util
import logging
from pathlib import Path

import pytest
from test_logging_and_runner import KEY_SHAPED, PLAN_REPLY, SECRET, OkSearch, fake_client

from agent.models import ToolName

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "record_transcripts.py"
spec = importlib.util.spec_from_file_location("record_transcripts", SCRIPT)
record_transcripts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(record_transcripts)


@pytest.fixture(autouse=True)
def restore_logging(monkeypatch):
    monkeypatch.setattr("agent.orchestrator.time.sleep", lambda _s: None)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers, root.level = handlers, level


def test_transcript_has_plan_steps_and_report_in_one_file(tmp_path):
    client, settings = fake_client(PLAN_REPLY)
    scenario = record_transcripts.SCENARIOS[1]                       # the induced-failure scenario
    path = record_transcripts.record(scenario, settings, out_dir=tmp_path, client=client,
                                     tools={ToolName.WEB_SEARCH: OkSearch()}, log_dir=tmp_path)
    text = path.read_text()
    assert path.name == "sample_2_induced_failure.md"
    assert '$ python -m agent.runner --inject-failure "Research and summarize' in text
    assert text.index("PLAN (made before execution)") < text.index("[live] T1 RUNNING") < text.index("RESULT")
    assert "[INDUCED]" in text and "## Final report" in text and "\n## Research report" in text
    assert SECRET not in text and KEY_SHAPED not in text
