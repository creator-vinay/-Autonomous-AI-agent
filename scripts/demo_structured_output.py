"""LIVE demo: Gemini structured output -> Pydantic validation -> self-correction.

The failure is induced deliberately: the prompt asks for a dependency on a task that
does not exist (T5). Gemini's JSON schema cannot catch this; our Pydantic validator can.

Run from the project root (venv active):
    python scripts/demo_structured_output.py

Every line printed comes from a real API call. Results can differ between runs
because the LLM is not deterministic; the script reports whatever actually happened.
"""

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # allow "import agent"

from agent.config import load_settings  # noqa: E402
from agent.llm_client import GeminiClient, LLMError, LLMOutputValidationError  # noqa: E402
from agent.models import ExecutionPlan  # noqa: E402

INDUCED_FAILURE_PROMPT = (
    "Create a research plan with exactly 3 tasks (T1, T2, T3) for: solar energy growth in 2025. "
    "Tools: web_search, calculator, none. Make T3 depend on T5."
)


def show_plan(plan: ExecutionPlan) -> None:
    for task in plan.tasks:
        print(f"    {task.id}  tool={task.tool.value:<10} depends_on={task.depends_on}  input={task.tool_input!r}")


def run_scenario(client: GeminiClient, title: str, max_corrections: int) -> None:
    print(f"\n=== {title} (LIVE, max_corrections={max_corrections}) ===")
    try:
        result = client.generate_structured(INDUCED_FAILURE_PROMPT, ExecutionPlan, max_corrections)
    except LLMOutputValidationError as exc:
        print("  RESULT    : FAILED (reported honestly, no invalid plan returned)")
        print(f"  ERRORS    : {exc.validation_errors}")
        return
    except LLMError as exc:  # API problem (quota, network, ...): not a validation result
        print(f"  RESULT    : API ERROR [{type(exc).__name__}] - demo could not run this scenario")
        print(f"  DETAIL    : {exc}")
        return
    if result.corrections == 0:
        print("  NOTE      : Gemini's first answer was already valid, so no failure occurred this run.")
    else:
        print(f"  DETECTED  : {result.corrected_errors}")
        print(f"  RECOVERED : valid plan after {result.corrections} correction request(s)")
    print(f"  MODEL     : {result.model_version}")
    show_plan(result.data)


def main() -> None:
    # stdout (not stderr) so log lines and printed lines appear in the correct order.
    logging.basicConfig(level=logging.INFO, format="  [log] %(levelname)s %(message)s", stream=sys.stdout)
    logging.getLogger("google_genai").setLevel(logging.WARNING)
    logging.getLogger("httpx2").setLevel(logging.WARNING)

    client = GeminiClient(load_settings())
    print(f"PROMPT: {INDUCED_FAILURE_PROMPT}")
    run_scenario(client, "Scenario 1: correction allowed", max_corrections=1)
    run_scenario(client, "Scenario 2: correction NOT allowed", max_corrections=0)


if __name__ == "__main__":
    main()
