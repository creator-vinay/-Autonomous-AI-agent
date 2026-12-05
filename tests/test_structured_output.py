"""Module 3 tests: GeminiClient.generate_structured() validation and self-correction.

Unit tests use a fake SDK client. Live tests are marked `integration`.
"""

from types import SimpleNamespace
from unittest import mock

import pytest

from agent.config import ConfigError, Settings, load_settings
from agent.llm_client import GeminiClient, LLMAuthError, LLMOutputValidationError
from agent.models import ExecutionPlan, ToolName
from google.genai import errors

VALID_PLAN = (
    '{"goal": "Research solar growth", "tasks": ['
    '{"id": "T1", "description": "Search for solar data", "tool": "web_search", '
    '"tool_input": "solar capacity 2025", "expected_output": "Search results", "depends_on": []},'
    '{"id": "T2", "description": "Summarise the findings", "tool": "none", '
    '"tool_input": null, "expected_output": "Short summary", "depends_on": ["T1"]}]}'
)
# Valid JSON, but breaks our rule: T2 depends on a task that does not exist.
UNKNOWN_DEPENDENCY_PLAN = VALID_PLAN.replace('"depends_on": ["T1"]', '"depends_on": ["T7"]')
TRUNCATED_JSON = VALID_PLAN[:60]


def reply(text):
    return SimpleNamespace(text=text, model_version="gemini-test-model")


def make_client(replies):
    fake_sdk = mock.MagicMock()
    fake_sdk.models.generate_content.side_effect = replies
    settings = Settings(gemini_api_key="fake-key", gemini_model="gemini-test")
    return GeminiClient(settings, sdk_client=fake_sdk, sleep=lambda _: None), fake_sdk


def test_valid_output_first_time():
    client, fake_sdk = make_client([reply(VALID_PLAN)])
    result = client.generate_structured("plan this", ExecutionPlan)

    assert isinstance(result.data, ExecutionPlan)
    assert result.data.tasks[0].tool == ToolName.WEB_SEARCH
    assert result.corrections == 0
    config = fake_sdk.models.generate_content.call_args.kwargs["config"]
    assert config["response_mime_type"] == "application/json"
    assert config["response_schema"] is ExecutionPlan


@pytest.mark.parametrize("bad_output", [TRUNCATED_JSON, UNKNOWN_DEPENDENCY_PLAN, ""])
def test_invalid_output_is_corrected(bad_output):
    client, fake_sdk = make_client([reply(bad_output), reply(VALID_PLAN)])
    result = client.generate_structured("plan this", ExecutionPlan)

    assert result.corrections == 1
    assert result.corrected_errors  # the original problem is recorded, not hidden
    assert fake_sdk.models.generate_content.call_count == 2

    correction_prompt = fake_sdk.models.generate_content.call_args_list[1].kwargs["contents"]
    assert correction_prompt.startswith("plan this")         # original request kept
    assert "failed validation" in correction_prompt          # Gemini is told what went wrong


def test_correction_prompt_contains_exact_error():
    client, fake_sdk = make_client([reply(UNKNOWN_DEPENDENCY_PLAN), reply(VALID_PLAN)])
    client.generate_structured("plan this", ExecutionPlan)
    correction_prompt = fake_sdk.models.generate_content.call_args_list[1].kwargs["contents"]
    assert "unknown task(s): ['T7']" in correction_prompt


def test_still_invalid_after_corrections_raises():
    client, fake_sdk = make_client([reply(TRUNCATED_JSON)] * 5)
    with pytest.raises(LLMOutputValidationError) as info:
        client.generate_structured("plan this", ExecutionPlan, max_corrections=1)

    assert fake_sdk.models.generate_content.call_count == 2  # bounded: 1 try + 1 correction
    assert info.value.validation_errors
    assert info.value.retryable is False


def test_zero_corrections_fails_immediately():
    client, fake_sdk = make_client([reply(TRUNCATED_JSON), reply(VALID_PLAN)])
    with pytest.raises(LLMOutputValidationError):
        client.generate_structured("plan this", ExecutionPlan, max_corrections=0)
    assert fake_sdk.models.generate_content.call_count == 1


def test_api_errors_are_not_treated_as_validation_errors():
    bad_key = errors.ClientError(
        400, {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "API key not valid."}}
    )
    client, fake_sdk = make_client([bad_key])
    with pytest.raises(LLMAuthError):
        client.generate_structured("plan this", ExecutionPlan)
    assert fake_sdk.models.generate_content.call_count == 1


@pytest.mark.parametrize("bad_prompt", ["", "  ", None])
def test_empty_prompt_rejected_without_api_call(bad_prompt):
    client, fake_sdk = make_client([reply(VALID_PLAN)])
    with pytest.raises(ValueError):
        client.generate_structured(bad_prompt, ExecutionPlan)
    fake_sdk.models.generate_content.assert_not_called()


# ---------------------------------------------------------- live tests ----


@pytest.fixture
def live_client():
    try:
        return GeminiClient(load_settings())
    except ConfigError:
        pytest.skip("GEMINI_API_KEY not configured")


@pytest.mark.integration
def test_live_structured_plan(live_client):
    result = live_client.generate_structured(
        "Create a short research plan (2-4 tasks) for: compare solar and wind energy growth in 2025. "
        "Available tools: web_search, calculator, none.",
        ExecutionPlan,
    )
    assert 1 <= len(result.data.tasks) <= 8
    assert any(t.tool == ToolName.WEB_SEARCH for t in result.data.tasks)
