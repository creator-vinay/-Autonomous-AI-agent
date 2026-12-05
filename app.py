"""Streamlit UI for the Agentic AI Research & Analysis Assistant.

Run (project root, venv active):
    streamlit run app.py

The agent runs in a background thread (agent/job.py); this script only shows its progress.
Streamlit re-runs this script on every click. While the agent works, only the progress box
(a fragment) refreshes every POLL_SECONDS; when the run ends the whole page is redrawn.
Reports are offered as downloads and are not saved on disk by the UI.
"""

import dataclasses

import streamlit as st

from agent.config import ConfigError, Settings, load_settings
from agent.job import AgentJob
from agent.planner import MAX_GOAL_CHARS, InvalidGoalError, validate_goal
from agent.report import has_answer_step, render_markdown
from agent.trace import render_trace

POLL_SECONDS = 1.0
EXAMPLE_GOAL = "Compare US solar installations in 2025 with 2024 and calculate the percentage change"
# (label, Settings field, minimum, maximum, step)
LIMIT_INPUTS = [
    ("Time limit (seconds)", "max_run_seconds", 10, 1800, 10),
    ("Max tool calls", "max_tool_calls", 1, 50, 1),
    ("Max Gemini requests", "max_llm_requests", 1, 50, 1),
]
OUTCOME_BANNER = {
    "complete": (st.success, "Every planned task finished."),
    "partial": (st.warning, "Partial result: some tasks did not complete. See Gaps in the report."),
    "stopped": (st.warning, "The run stopped early: {reason}."),
    "no_results": (st.error, "No task completed. See Gaps in the report."),
}


def settings_with_limits(settings: Settings) -> Settings:
    """Settings from .env, with the limits chosen in the sidebar."""
    chosen = {field: int(st.session_state[field]) for _, field, *_ in LIMIT_INPUTS if field in st.session_state}
    return dataclasses.replace(settings, **chosen)


def start_run() -> None:
    """Run button callback. Reads the goal from session state (current value, not a stale one).

    The previous result is cleared first: otherwise an error for the new goal would appear
    above the old report, which looks as if that report belonged to the new goal.
    """
    st.session_state.pop("form_error", None)
    st.session_state.pop("job", None)
    try:
        goal = validate_goal(st.session_state.get("goal", ""))  # instant feedback, no API call
        settings = settings_with_limits(load_settings())
    except (InvalidGoalError, ConfigError) as exc:
        st.session_state.form_error = str(exc)
        return
    inject = bool(st.session_state.get("inject_failure", False))
    st.session_state.job = AgentJob(goal, settings, inject_failure=inject).start()


def stop_run() -> None:
    job = st.session_state.get("job")
    if job is not None:
        job.cancel()


def sidebar(settings: Settings, running: bool) -> None:
    with st.sidebar:
        st.header("Settings")
        fallback = ", ".join(settings.gemini_fallback_models) or "none"
        st.markdown(f"**Model:** `{settings.gemini_model}`  \n**Fallback:** `{fallback}`  \n"
                    f"**Search:** DDGS `{settings.search_backend}`  \n**API key:** configured (never shown)")
        st.subheader("Limits for one run")
        for label, field, low, high, step in LIMIT_INPUTS:
            default = min(max(getattr(settings, field), low), high)
            st.number_input(label, min_value=low, max_value=high, value=default, step=step, key=field,
                            disabled=running)
        st.caption("Free tier: about 20 Gemini requests per day per model. A typical run uses 3 to 5.")
        st.subheader("Demo")
        st.checkbox("Make the first web search fail on purpose", key="inject_failure", disabled=running,
                    help="Fault injection: the failure is labelled [INDUCED]; watch the agent recover.")


def event_lines(job: AgentJob) -> str:
    return "\n".join(f"{e.timestamp:%H:%M:%S}  {e.message}" for e in job.events()) or "Planning..."


@st.fragment(run_every=POLL_SECONDS)
def live_progress() -> None:
    """Refreshes itself while the agent runs; redraws the whole page when the run ends."""
    job: AgentJob | None = st.session_state.get("job")
    if job is None:
        return
    if not job.running:
        st.rerun(scope="app")
    label = "Stopping after the current step..." if job.cancel_requested else "The agent is working..."
    with st.status(label, expanded=True):
        if job.plan_text:
            st.markdown("**Plan** (made before execution)")
            st.code(job.plan_text, language=None)
        st.markdown("**Steps so far**")
        st.code(event_lines(job), language=None)


def show_result(job: AgentJob) -> None:
    result, report = job.result, job.result.report
    show_banner, text = OUTCOME_BANNER[report.outcome]
    if report.outcome == "complete" and not has_answer_step(report):
        show_banner, text = st.info, ("All planned searches finished, but this plan had no calculation or "
                                      "analysis step, so there is no written answer. The evidence is in the report.")
    show_banner(text.format(reason=report.stop_reason))

    usage = result.usage
    cols = st.columns(4)
    cols[0].metric("Tasks", report.progress.split(",")[0])
    cols[1].metric("Time", f"{usage.get('elapsed_seconds', 0)} s")
    cols[2].metric("Tool calls", usage.get("tool_calls", 0))
    cols[3].metric("Gemini requests", usage.get("llm_requests", 0))

    markdown = render_markdown(report)
    report_tab, plan_tab, trace_tab, events_tab = st.tabs(["Report", "Plan", "Execution trace", "Live events"])
    with report_tab:
        left, right, _ = st.columns([1, 1, 4])
        left.download_button("Download Markdown", markdown, file_name=f"report-{report.run_id}.md",
                             mime="text/markdown", on_click="ignore", key="download_md")
        right.download_button("Download JSON", report.model_dump_json(indent=2),
                              file_name=f"report-{report.run_id}.json", mime="application/json",
                              on_click="ignore", key="download_json")
        st.markdown(markdown)  # web text inside is escaped by the report; raw HTML stays disabled
    with plan_tab:
        st.caption("The plan exactly as it was made, before any task ran.")
        st.code(job.plan_text or "(no plan)", language=None)
    with trace_tab:
        st.code(render_trace(result.trace), language=None)
    with events_tab:
        st.code(event_lines(job), language=None)
    st.caption(f"Run {result.run_id}. Log file: logs/{result.log_file.name}")


def main() -> None:
    st.set_page_config(page_title="Research Assistant", layout="wide")
    st.title("Agentic Research Assistant")
    st.caption("Gemini plans the research, web search finds evidence, a safe calculator does the math, "
               "and the report cites a real source for every figure. Missing evidence is reported, not guessed.")

    try:
        settings = load_settings()
    except ConfigError as exc:
        st.error(f"Setup needed: {exc}")
        settings = None

    job: AgentJob | None = st.session_state.get("job")
    running = job is not None and job.running
    if settings:
        sidebar(settings, running)

    st.text_area("Research goal", key="goal", placeholder=f"e.g. {EXAMPLE_GOAL}", max_chars=MAX_GOAL_CHARS,
                 height=100, disabled=running)
    run_col, stop_col, _ = st.columns([1, 1, 6])
    run_col.button("Run", key="run", type="primary", on_click=start_run, disabled=running or settings is None)
    stop_col.button("Stop", key="stop", on_click=stop_run,
                    disabled=not running or job.cancel_requested)
    if st.session_state.get("form_error"):
        st.error(st.session_state.form_error)

    if job is None:
        return
    if running:
        live_progress()
    elif job.error:
        st.error(f"The agent could not run this goal. {job.error}")
    else:
        show_result(job)


main()
