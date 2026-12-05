"""Evidence-based research report (Markdown + JSON), built from a finished run.

Rules:
- No LLM call: the report is assembled from the trace only, so it cannot add new claims.
- Every source is a URL a search engine really returned in this run, numbered [1], [2] ...
- Calculated figures show their exact quote and source. Analysis text written by Gemini is
  labelled as such, and any number or link in it that is not in the evidence is flagged.
- Failed / skipped tasks, missing evidence and the stop reason are listed, never hidden.
- Text from the web is escaped for Markdown and cleaned of secrets before it is written.
"""

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from agent.config import PROJECT_ROOT
from agent.models import RecoveryEvent, TaskStatus, ToolName, ToolResult
from agent.orchestrator import ancestors
from agent.sanitize import redact_secrets, short_text
from agent.trace import ExecutionTrace, TaskRecord

REPORT_DIR = PROJECT_ROOT / "reports"
SCHEMA_VERSION = 1
MAX_SNIPPET_CHARS = 300
MAX_QUOTE_CHARS = 300

# 1,088 / 43.1 / 14 - but not the "1" in "T1" or the "5" in "v2.5".
_NUMBER = re.compile(r"(?<![\w.])\d+(?:,\d{3})*(?:\.\d+)?")
_LINK = re.compile(r"https?://[^\s<>\"'()\[\]]+")
_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|#])")

Outcome = Literal["complete", "partial", "stopped", "no_results"]


# ------------------------------------------------------------------ models ----

class Source(BaseModel):
    id: int
    url: str
    title: str
    found_by: list[str]          # search task ids that returned this URL
    used_in_answer: bool = False


class EvidenceItem(BaseModel):
    source_id: int
    title: str
    snippet: str


class SearchFinding(BaseModel):
    task_id: str
    description: str
    query: str                   # the query that produced the results (may be revised)
    planned_query: str | None
    results: list[EvidenceItem]


class FigureCitation(BaseModel):
    name: str
    value: float
    quote: str
    source_id: int
    source_task: str


class CalculationFinding(BaseModel):
    task_id: str
    description: str
    result: float
    expression: str
    formula: str | None          # with figure names; None if the plan gave the numbers directly
    figures: list[FigureCitation]


class AnalysisFinding(BaseModel):
    task_id: str
    description: str
    based_on: list[str]
    text: str                    # written by Gemini
    cited_source_ids: list[int]
    unverified_numbers: list[str]
    unverified_links: list[str]


class Gap(BaseModel):
    task_id: str | None
    kind: Literal["failed", "skipped", "partial_evidence", "stopped"]
    detail: str


class TaskSummary(BaseModel):
    id: str
    tool: str
    status: str
    attempts: int
    duration_seconds: float | None
    summary: str


class Report(BaseModel):
    schema_version: int = SCHEMA_VERSION
    run_id: str
    generated_at: datetime
    goal: str
    objective: str
    outcome: Outcome
    progress: str
    stop_reason: str | None
    calculations: list[CalculationFinding]
    analyses: list[AnalysisFinding]
    searches: list[SearchFinding]
    gaps: list[Gap]
    caveats: list[str]
    tasks: list[TaskSummary]
    recoveries: list[RecoveryEvent]
    sources: list[Source]
    planner_model: str | None
    usage: dict[str, Any] = Field(default_factory=dict)
    log_file: str | None = None  # file name only (a full path would reveal the user's folders)


# -------------------------------------------------------- number checking ----

def _decimals(token: str) -> int:
    return len(token.split(".")[1]) if "." in token else 0


def numbers_in(text: str) -> list[str]:
    """Number tokens as written, links removed first: 'grew 14% to 1,088 MW' -> ['14', '1,088']."""
    return _NUMBER.findall(_LINK.sub(" ", text))


def unverified_numbers(text: str, known: set[float]) -> list[str]:
    """Numbers in `text` that do not come from the evidence.

    A number counts as found if it equals an evidence number, or if it is written with
    decimals and an evidence number rounds to it (13.98 is found when 13.9828 is known).
    This is a warning for the reader, not a proof.
    """
    flagged: list[str] = []
    for token in numbers_in(text):
        value, places = float(token.replace(",", "")), _decimals(token)
        found = any(
            abs(k - value) < 1e-9 or (places and abs(round(k, places) - value) < 1e-9) for k in known
        )
        if not found and token not in flagged:
            flagged.append(token)
    return flagged


def _links_in(text: str) -> list[str]:
    return list(dict.fromkeys(link.rstrip(".,;:!?") for link in _LINK.findall(text)))


def _url_key(url: str) -> str:
    return url.strip().rstrip("/").lower()


# ---------------------------------------------------------------- building ----

def _last_success(record: TaskRecord) -> ToolResult | None:
    if record.status != TaskStatus.COMPLETED:
        return None
    return next((r for r in reversed(record.tool_results) if r.success), None)


def _outcome(trace: ExecutionTrace) -> Outcome:
    counts = trace.counts()
    if trace.stop_reason:
        return "stopped"
    if counts[TaskStatus.COMPLETED] == len(trace.tasks):
        return "complete"
    return "partial" if counts[TaskStatus.COMPLETED] else "no_results"


class _Builder:
    def __init__(self, trace: ExecutionTrace):
        self.trace = trace
        self.sources: dict[str, Source] = {}       # url key -> source
        self.search_items: dict[str, list[dict]] = {}  # task id -> raw results
        self.calc_numbers: dict[str, set[float]] = {}  # task id -> numbers from the calculation

    def source_for(self, url: str, title: str, task_id: str) -> Source:
        key = _url_key(url)
        source = self.sources.get(key)
        if source is None:
            source = Source(id=len(self.sources) + 1, url=redact_secrets(url.strip()),
                            title=short_text(title or url, 200), found_by=[])
            self.sources[key] = source
        if task_id not in source.found_by:
            source.found_by.append(task_id)
        return source

    def searches(self) -> list[SearchFinding]:
        findings = []
        for record in self.trace.tasks:
            result = _last_success(record)
            if record.task.tool != ToolName.WEB_SEARCH or result is None:
                continue
            items = [i for i in (result.output or []) if isinstance(i, dict) and i.get("url")]
            self.search_items[record.task.id] = items
            planned = record.task.tool_input
            findings.append(SearchFinding(
                task_id=record.task.id,
                description=short_text(record.task.description, 300),
                query=short_text(result.tool_input, 300),
                planned_query=short_text(planned, 300) if planned and planned != result.tool_input else None,
                results=[
                    EvidenceItem(source_id=self.source_for(i["url"], i.get("title", ""), record.task.id).id,
                                 title=short_text(i.get("title") or i["url"], 200),
                                 snippet=short_text(i.get("snippet", ""), MAX_SNIPPET_CHARS))
                    for i in items
                ],
            ))
        return findings

    def calculations(self) -> list[CalculationFinding]:
        findings = []
        for record in self.trace.tasks:
            result = _last_success(record)
            if record.task.tool != ToolName.CALCULATOR or result is None:
                continue
            output = result.output if isinstance(result.output, dict) else {"result": result.output}
            figures = []
            for fig in output.get("figures", []):
                source = self.source_for(fig["url"], fig.get("title", ""), fig["source_task"])
                source.used_in_answer = True
                figures.append(FigureCitation(
                    name=fig["name"], value=fig["value"], quote=short_text(fig["quote"], MAX_QUOTE_CHARS),
                    source_id=source.id, source_task=fig["source_task"],
                ))
            expression = output.get("expression") or result.tool_input
            value = float(output["result"])
            self.calc_numbers[record.task.id] = (
                {abs(value)} | {abs(f.value) for f in figures} | {float(n.replace(",", "")) for n in numbers_in(expression)}
            )
            findings.append(CalculationFinding(
                task_id=record.task.id, description=short_text(record.task.description, 300),
                result=value, expression=expression, formula=output.get("formula"), figures=figures,
            ))
        return findings

    def analyses(self) -> list[AnalysisFinding]:
        findings = []
        for record in self.trace.tasks:
            result = _last_success(record)
            if record.task.tool != ToolName.NONE or result is None:
                continue
            text = redact_secrets(str(result.output or "")).strip()
            known_numbers: set[float] = set()
            known_urls: dict[str, Source] = {}
            for dep in ancestors(self.trace, record.task.id):
                known_numbers |= self.calc_numbers.get(dep, set())
                for item in self.search_items.get(dep, []):
                    known_urls[_url_key(item["url"])] = self.sources[_url_key(item["url"])]
                    raw = f"{item.get('title', '')} {item.get('snippet', '')}"
                    known_numbers |= {float(n.replace(",", "")) for n in numbers_in(raw)}
            cited, unknown_links = [], []
            for link in _links_in(text):
                source = known_urls.get(_url_key(link))
                if source is None:
                    unknown_links.append(redact_secrets(link))
                elif source.id not in cited:
                    cited.append(source.id)
                    source.used_in_answer = True
            findings.append(AnalysisFinding(
                task_id=record.task.id, description=short_text(record.task.description, 300),
                based_on=[d for d in record.task.depends_on if _last_success(self.trace.record(d))],
                text=text, cited_source_ids=cited,
                unverified_numbers=unverified_numbers(text, known_numbers), unverified_links=unknown_links,
            ))
        return findings

    def gaps(self) -> list[Gap]:
        gaps = []
        if self.trace.stop_reason:
            gaps.append(Gap(task_id=None, kind="stopped", detail=short_text(self.trace.stop_reason)))
        for record in self.trace.tasks:
            if record.status in (TaskStatus.FAILED, TaskStatus.SKIPPED):
                gaps.append(Gap(task_id=record.task.id, kind=record.status.value,
                                detail=short_text(record.summary or "no reason recorded", 1000)))
            for note in record.notes:
                if note.startswith("continues with partial evidence"):
                    gaps.append(Gap(task_id=record.task.id, kind="partial_evidence", detail=short_text(note)))
        return gaps


def _caveats(trace: ExecutionTrace, calculations: list[CalculationFinding], analyses: list[AnalysisFinding]) -> list[str]:
    caveats = []
    if any("[INDUCED]" in event.error_message for event in trace.recovery_events):
        caveats.append("This run included a failure caused ON PURPOSE (fault injection, marked [INDUCED]) "
                       "to demonstrate recovery; it is not a real-world error.")
    caveats += [
        "Evidence comes from search-result snippets; the full pages were not read.",
        "Search results depend on the search engines at run time and can differ between runs.",
    ]
    if calculations:
        caveats.append("Each figure is checked to be quoted word for word from a snippet, but units and "
                       "definitions are not checked automatically (e.g. GWdc vs GW). Compare the quotes.")
    if analyses:
        caveats.append("Analysis text is written by Gemini from the evidence only; numbers and links that "
                       "are not in the evidence are flagged under the analysis.")
    return caveats


def build_report(
    trace: ExecutionTrace,
    run_id: str,
    usage: dict[str, Any] | None = None,
    log_file: Path | None = None,
    now: datetime | None = None,
) -> Report:
    """Turn a finished trace into a report. Pure function: no LLM call, no network."""
    builder = _Builder(trace)
    searches = builder.searches()        # first: numbers the sources [1], [2] ... in plan order
    calculations = builder.calculations()
    analyses = builder.analyses()
    return Report(
        run_id=run_id,
        generated_at=now or datetime.now(timezone.utc),
        goal=redact_secrets(trace.goal),
        objective=redact_secrets(trace.objective),
        outcome=_outcome(trace),
        progress=trace.progress_line(),
        stop_reason=trace.stop_reason,
        calculations=calculations,
        analyses=analyses,
        searches=searches,
        gaps=builder.gaps(),
        caveats=_caveats(trace, calculations, analyses),
        tasks=[
            TaskSummary(id=r.task.id, tool=r.task.tool.value, status=r.status.value, attempts=r.attempts,
                        duration_seconds=r.duration_seconds, summary=short_text(r.summary or "-", 200))
            for r in trace.tasks
        ],
        recoveries=list(trace.recovery_events),
        sources=sorted(builder.sources.values(), key=lambda s: s.id),
        planner_model=trace.planner_model,
        usage=usage or {},
        log_file=log_file.name if log_file else None,
    )


# --------------------------------------------------------------- Markdown ----

def _md(text: object, limit: int = 300) -> str:
    """Untrusted text as safe inline Markdown: one line, no secrets, special characters escaped."""
    return _MD_SPECIAL.sub(r"\\\1", short_text(text, limit))


def _md_url(url: str) -> str:
    return "<" + url.replace(" ", "%20").replace("<", "%3C").replace(">", "%3E") + ">"


def _code(text: str) -> str:
    return "`" + text.replace("`", "'") + "`"


def _refs(ids: list[int]) -> str:
    return ", ".join(f"[{i}]" for i in ids)


def has_answer_step(report: Report) -> bool:
    """Did the plan contain a calculation or analysis task (a step that answers the goal)?"""
    return any(t.tool in (ToolName.CALCULATOR.value, ToolName.NONE.value) for t in report.tasks)


OUTCOME_TEXT = {
    "complete": "Complete: every planned task finished",
    "partial": "Partial: some tasks did not complete (see Gaps)",
    "stopped": "Stopped early: {reason}",
    "no_results": "No results: no task completed (see Gaps)",
}


def render_markdown(report: Report) -> str:
    out: list[str] = ["# Research report", ""]
    outcome = OUTCOME_TEXT[report.outcome].format(reason=_md(report.stop_reason or ""))
    out += [
        f"**Goal:** {_md(report.goal, 500)}  ",
        f"**Objective:** {_md(report.objective, 500)}  ",
        f"**Outcome:** {outcome} ({report.progress})  ",
        f"**Run:** {report.run_id}, {report.generated_at:%Y-%m-%d %H:%M} UTC",
        "",
        "## Answer",
        "",
    ]
    if not report.calculations and not report.analyses:
        if has_answer_step(report):
            out += ["No calculation or analysis result was produced in this run. "
                    "The search evidence that was found is listed below; see Gaps for what is missing.", ""]
        else:
            out += ["The plan for this goal had no calculation or analysis step, so no written answer was "
                    "produced. The search evidence is listed below.", ""]

    for calc in report.calculations:
        out += [f"### {calc.task_id}: {_md(calc.description)}", "",
                f"**Result: {calc.result:g}**, computed by the calculator as {_code(calc.expression)}"]
        if calc.formula:
            out[-1] += f" (formula: {_code(calc.formula)})"
        out.append("")
        if calc.figures:
            out += ["Figures used (each quote was found word for word in the source's search snippet):", ""]
            out += [f"- {_code(f.name)} = {f.value:g}: \"{_md(f.quote, MAX_QUOTE_CHARS)}\" [{f.source_id}]"
                    for f in calc.figures]
            out.append("")

    for analysis in report.analyses:
        based_on = ", ".join(analysis.based_on) or "earlier tasks"
        out += [f"### {analysis.task_id}: {_md(analysis.description)}", "",
                f"*Written by Gemini using only the results of {based_on}.*", ""]
        text = analysis.text.replace("<", "&lt;").replace(">", "&gt;")
        out += ["> " + line if line.strip() else ">" for line in text.splitlines()]
        out.append("")
        out.append(f"Sources cited: {_refs(analysis.cited_source_ids) or 'none'}")
        if analysis.unverified_numbers:
            out += ["", "**Check:** numbers not found in the evidence: " + ", ".join(analysis.unverified_numbers)]
        if analysis.unverified_links:
            out += ["", "**Check:** links that the search did not return: "
                    + ", ".join(_md_url(u) for u in analysis.unverified_links)]
        out.append("")

    out += ["## Evidence", ""]
    if not report.searches:
        out += ["No search task completed.", ""]
    for search in report.searches:
        out += [f"### {search.task_id}: {_md(search.description)}", "", f"Query: \"{_md(search.query)}\""]
        if search.planned_query:
            out[-1] += f" (revised from \"{_md(search.planned_query)}\")"
        out.append("")
        out += [f"- [{item.source_id}] **{_md(item.title, 200)}**: {_md(item.snippet, MAX_SNIPPET_CHARS)}"
                for item in search.results] or ["- (no results)"]
        out.append("")

    out += ["## Gaps and limitations", ""]
    if report.gaps:
        for gap in report.gaps:
            where = f"{gap.task_id} " if gap.task_id else "Run "
            out.append(f"- {where}({gap.kind.replace('_', ' ')}): {_md(gap.detail, 1000)}")
    else:
        out.append("- Every planned task completed.")
    out += [f"- {c}" for c in report.caveats]
    out.append("")

    out += ["## How the agent worked", "",
            "| Task | Tool | Status | Attempts | Time | Result |", "|---|---|---|---|---|---|"]
    for t in report.tasks:
        seconds = f"{t.duration_seconds:.1f}s" if t.duration_seconds is not None else "-"
        out.append(f"| {t.id} | {t.tool} | {t.status} | {t.attempts} | {seconds} | {_md(t.summary, 200)} |")
    out.append("")
    if report.recoveries:
        out += ["Recovery steps:", ""]
        for event in report.recoveries:
            outcome_word = {True: "recovered", False: "not recovered", None: "unknown"}[event.succeeded]
            out.append(f"- {event.task_id} attempt {event.attempt}: {event.error_type} "
                       f"({_md(event.error_message, 150)}) -> {event.action.value} "
                       f"({_md(event.action_detail, 150)}), {outcome_word}")
        out.append("")

    out += ["## Sources", ""]
    if not report.sources:
        out.append("No sources.")
    for source in report.sources:
        used = ", used in the answer" if source.used_in_answer else ""
        out.append(f"- [{source.id}] {_md(source.title, 200)}. {_md_url(source.url)} "
                   f"(found by {', '.join(source.found_by)}{used})")
    out.append("")

    u = report.usage
    out += ["## Run details", "", f"- Planner model: {_md(report.planner_model or 'unknown')}"]
    if u:
        out.append(f"- Usage: {u.get('elapsed_seconds', '?')}s, {u.get('tool_calls', '?')} tool calls, "
                   f"{u.get('llm_requests', '?')} Gemini requests (incl. planning and retries); "
                   f"limits: {u.get('limits', {})}")
    if report.log_file:
        out.append(f"- Log file: logs/{report.log_file}")
    out += ["- This report was assembled from the run's trace by code; no extra LLM call was made.", ""]
    return "\n".join(out)


# ------------------------------------------------------------------ saving ----

def save_report(report: Report, out_dir: Path = REPORT_DIR) -> tuple[Path, Path]:
    """Write report-<time>-<run id>.md and .json; return both paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"report-{report.generated_at:%Y%m%d-%H%M%S}-{report.run_id}"
    md_path, json_path = out_dir / f"{stem}.md", out_dir / f"{stem}.json"
    md_path.write_text(render_markdown(report), encoding="utf-8")
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return md_path, json_path
