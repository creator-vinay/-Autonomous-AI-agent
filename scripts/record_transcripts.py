"""Record sample run transcripts: REAL runs (Gemini + web search), output saved unedited.

Each scenario runs the same code as `python -m agent.runner` and writes
docs/transcripts/sample_<n>_<name>.md with the console output (plan before execution,
live steps, final trace, usage) and the final report.

Costs about 3-5 Gemini requests per scenario (free tier: ~20/day per model), so you can
record one scenario at a time:
    python scripts/record_transcripts.py          # all three
    python scripts/record_transcripts.py 2        # only scenario 2
"""

import io
import logging
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import agent" when run as a script

from agent.config import PROJECT_ROOT, Settings, load_settings  # noqa: E402
from agent.logging_setup import setup_console_logging  # noqa: E402
from agent.report import render_markdown  # noqa: E402
from agent.runner import run_and_print  # noqa: E402

OUT_DIR = PROJECT_ROOT / "docs" / "transcripts"


@dataclass(frozen=True)
class Scenario:
    number: int
    name: str
    title: str
    goal: str
    inject_failure: bool = False


SCENARIOS = [
    Scenario(1, "calculation", "Search + evidence-checked calculation",
             "Compare US solar installations in 2025 with 2024 and calculate the percentage change"),
    Scenario(2, "induced_failure", "Deliberately induced search failure and recovery (Appendix A prompt)",
             "Research and summarize the top 3 developments in renewable energy from the last week",
             inject_failure=True),
    Scenario(3, "competitive_brief", "Competitive-landscape brief from public web data (Appendix A prompt)",
             "Produce a short competitive-landscape brief for Zerodha using public web data"),
]


def _demote_headings(markdown: str) -> str:
    """The report starts with '# ...'; inside the transcript it becomes '## ...'."""
    return "\n".join("#" + line if line.startswith("#") else line for line in markdown.splitlines())


def record(scenario: Scenario, settings: Settings, out_dir: Path = OUT_DIR, **run_kwargs) -> Path:
    """Run one scenario and write its transcript. run_kwargs: test fakes (client, tools, log_dir)."""
    buffer = io.StringIO()

    def write(line: str) -> None:
        print(line)
        buffer.write(line + "\n")

    class Tee(io.TextIOBase):  # [log] lines go to the console AND the transcript
        def write(self, text: str) -> int:
            sys.stdout.write(text)
            return buffer.write(text)

    setup_console_logging(secrets=[settings.gemini_api_key], level=logging.WARNING, stream=Tee())
    started = datetime.now(timezone.utc)
    flag = "--inject-failure " if scenario.inject_failure else ""
    write(f'$ python -m agent.runner {flag}"{scenario.goal}"')
    result = run_and_print(scenario.goal, settings, inject_failure=scenario.inject_failure, write=write,
                           report_dir=None, **run_kwargs)

    lines = [
        f"# Sample run {scenario.number}: {scenario.title}",
        "",
        f"- Recorded: {started:%Y-%m-%d %H:%M} UTC by `scripts/record_transcripts.py`",
        "- Real Gemini and real web search. The output below is not edited.",
    ]
    if scenario.inject_failure:
        lines.append("- `--inject-failure`: the first web search fails ON PURPOSE (marked [INDUCED]) to show recovery.")
    lines += ["", "## Console output", "", "```text", buffer.getvalue().rstrip(), "```", ""]
    if result is not None:
        lines += ["## Final report (Markdown, as produced by the agent)", "",
                  _demote_headings(render_markdown(result.report)), ""]
    text = "\n".join(lines)

    leaked = settings.gemini_api_key in text
    if leaked:  # never print the key itself
        raise RuntimeError("API key found in the transcript; nothing was written")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"sample_{scenario.number}_{scenario.name}.md"
    path.write_text(text, encoding="utf-8")
    return path


def main(argv: list[str]) -> int:
    wanted = {int(a) for a in argv} or {s.number for s in SCENARIOS}
    settings = load_settings()
    for scenario in SCENARIOS:
        if scenario.number in wanted:
            print(f"\n######## Scenario {scenario.number}: {scenario.title}\n")
            print(f"\nSaved: {record(scenario, settings).relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
