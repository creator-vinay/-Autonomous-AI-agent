"""Module 2 tests: configuration and Gemini client error handling.

Unit tests use a fake SDK client (no internet, no API quota used).
The single live test is marked `integration` and runs only with:  pytest -m integration
"""

import os
from types import SimpleNamespace
from unittest import mock

import httpx2
import pytest
from google.genai import errors

from agent.config import DEFAULT_MODEL, ConfigError, Settings, load_settings
from agent.llm_client import (
    GeminiClient,
    LLMAuthError,
    LLMNetworkError,
    LLMQuotaExhaustedError,
    LLMRateLimitError,
    LLMRequestError,
    LLMResponseError,
    LLMServerError,
    LLMTimeoutError,
    classify_error,
)

# ------------------------------------------------------------ helpers ----


def api_error(code: int, status: str, message: str, reason: str | None = None) -> errors.APIError:
    """Build an SDK error shaped like the real Gemini error JSON."""
    body = {"error": {"code": code, "status": status, "message": message}}
    if reason:
        body["error"]["details"] = [{"reason": reason}]
    error_class = errors.ClientError if code < 500 else errors.ServerError
    return error_class(code, body)


def ok_response(text: str = "Hello!", model_version: str = "gemini-test-model"):
    return SimpleNamespace(text=text, model_version=model_version)


def make_client(side_effect, max_retries: int = 2, fallbacks: tuple[str, ...] = ()):
    """GeminiClient with a fake SDK. `side_effect` = list of results/exceptions, one per call."""
    fake_sdk = mock.MagicMock()
    fake_sdk.models.generate_content.side_effect = side_effect
    sleeps: list[float] = []
    settings = Settings(
        gemini_api_key="fake-key",
        gemini_model="gemini-test",
        llm_max_retries=max_retries,
        gemini_fallback_models=fallbacks,
    )
    client = GeminiClient(settings, sdk_client=fake_sdk, sleep=sleeps.append)
    return client, fake_sdk, sleeps


@pytest.fixture
def clean_env():
    """Empty environment for config tests; the real environment is restored afterwards."""
    with mock.patch.dict(os.environ, clear=True):
        yield


# ------------------------------------------------------------- config ----


def test_load_settings_reads_values(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=abc123\nGEMINI_MODEL=my-model\nLLM_TIMEOUT_SECONDS=15\n")
    settings = load_settings(env_file)
    assert settings.gemini_api_key == "abc123"
    assert settings.gemini_model == "my-model"
    assert settings.llm_timeout_seconds == 15


def test_timeout_below_gemini_minimum_is_rejected(tmp_path, clean_env):
    # Regression test: Gemini returned "400 ... Minimum allowed deadline is 10s" in a live run.
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=abc\nLLM_TIMEOUT_SECONDS=5\n")
    with pytest.raises(ConfigError, match=">= 10"):
        load_settings(env_file)


def test_load_settings_uses_default_model(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=abc123\n")
    assert load_settings(env_file).gemini_model == DEFAULT_MODEL


@pytest.mark.parametrize("content", ["", "GEMINI_API_KEY=\n", "GEMINI_API_KEY=your_api_key_here\n"])
def test_missing_or_placeholder_key_is_rejected(tmp_path, clean_env, content):
    env_file = tmp_path / ".env"
    env_file.write_text(content)
    with pytest.raises(ConfigError, match="GEMINI_API_KEY"):
        load_settings(env_file)


def test_invalid_number_setting_is_rejected(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=abc\nLLM_TIMEOUT_SECONDS=ten\n")
    with pytest.raises(ConfigError, match="LLM_TIMEOUT_SECONDS"):
        load_settings(env_file)


def test_api_key_is_hidden_in_repr():
    settings = Settings(gemini_api_key="super-secret-value")
    assert "super-secret-value" not in repr(settings)


# ------------------------------------------------- error classification ----


@pytest.mark.parametrize(
    "exc, expected_type, retryable",
    [
        # Real shape observed live for an invalid key: 400, not 401.
        (api_error(400, "INVALID_ARGUMENT", "API key not valid.", "API_KEY_INVALID"), LLMAuthError, False),
        (api_error(403, "PERMISSION_DENIED", "Forbidden"), LLMAuthError, False),
        (api_error(404, "NOT_FOUND", "Model not found"), LLMRequestError, False),
        (api_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded"), LLMRateLimitError, True),
        (api_error(503, "UNAVAILABLE", "Overloaded"), LLMServerError, True),
        # Real shape observed live when the timeout passed: server-side 504.
        (api_error(504, "DEADLINE_EXCEEDED", "Deadline expired"), LLMTimeoutError, True),
        (httpx2.ReadTimeout("read timed out"), LLMTimeoutError, True),
        (httpx2.ConnectError("no internet"), LLMNetworkError, True),
    ],
)
def test_classify_error(exc, expected_type, retryable):
    error = classify_error(exc)
    assert type(error) is expected_type
    assert error.retryable is retryable


# ------------------------------------------------------ client behaviour ----


def test_successful_call_returns_text():
    client, fake_sdk, sleeps = make_client([ok_response("  Hi there  ")])
    result = client.generate_text("Say hi")
    assert result.text == "Hi there"
    assert result.model_version == "gemini-test-model"
    assert result.attempts == 1
    assert sleeps == []
    fake_sdk.models.generate_content.assert_called_once_with(model="gemini-test", contents="Say hi")


@pytest.mark.parametrize("bad_prompt", ["", "   ", None, 123])
def test_invalid_prompt_is_rejected_without_api_call(bad_prompt):
    client, fake_sdk, _ = make_client([ok_response()])
    with pytest.raises(ValueError):
        client.generate_text(bad_prompt)
    fake_sdk.models.generate_content.assert_not_called()


def test_invalid_key_is_not_retried():
    bad_key = api_error(400, "INVALID_ARGUMENT", "API key not valid.", "API_KEY_INVALID")
    client, fake_sdk, sleeps = make_client([bad_key, ok_response()])
    with pytest.raises(LLMAuthError):
        client.generate_text("hi")
    assert fake_sdk.models.generate_content.call_count == 1  # gave up immediately
    assert sleeps == []


def test_timeout_then_success_recovers():
    client, fake_sdk, sleeps = make_client([httpx2.ReadTimeout("slow"), ok_response("Recovered")])
    result = client.generate_text("hi")
    assert result.text == "Recovered"
    assert result.attempts == 2
    assert sleeps == [2.0]


def test_rate_limit_retries_with_increasing_delay():
    limit = api_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded")
    client, fake_sdk, sleeps = make_client([limit, limit, ok_response()])
    result = client.generate_text("hi")
    assert result.attempts == 3
    assert sleeps == [2.0, 4.0]  # exponential backoff


def test_retries_are_bounded_then_error_is_raised():
    timeout = httpx2.ConnectTimeout("timeout")
    client, fake_sdk, sleeps = make_client([timeout] * 10, max_retries=2)
    with pytest.raises(LLMTimeoutError):
        client.generate_text("hi")
    assert fake_sdk.models.generate_content.call_count == 3  # 1 attempt + 2 retries, never more
    assert len(sleeps) == 2


def test_network_error_exhausted():
    client, fake_sdk, _ = make_client([httpx2.ConnectError("offline")] * 3)
    with pytest.raises(LLMNetworkError):
        client.generate_text("hi")
    assert fake_sdk.models.generate_content.call_count == 3


def test_empty_response_raises():
    client, _, _ = make_client([ok_response(text=None)])
    with pytest.raises(LLMResponseError):
        client.generate_text("hi")


# ------------------------------------------------- quota (429) handling ----


def quota_error(quota_id: str, retry_delay: str) -> errors.ClientError:
    """Same JSON shape as the real 429 we received on 2026-12-05 (no secrets in it)."""
    body = {"error": {
        "code": 429,
        "status": "RESOURCE_EXHAUSTED",
        "message": "You exceeded your current quota.",
        "details": [
            {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{
                "quotaId": quota_id,
                "quotaValue": "20",
                "quotaDimensions": {"location": "global", "model": "gemini-3.6-flash"},
            }]},
            {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": retry_delay},
        ],
    }}
    return errors.ClientError(429, body)


DAILY_QUOTA = quota_error("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "17960s")
MINUTE_LIMIT = quota_error("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "12s")


def test_daily_quota_is_classified_as_not_retryable():
    error = classify_error(DAILY_QUOTA)
    assert type(error) is LLMQuotaExhaustedError
    assert error.retryable is False
    assert error.retry_after_seconds == 17960.0
    assert "gemini-3.6-flash" in str(error) and "20 requests/day" in str(error)


def test_daily_quota_is_not_retried():
    # Regression test: we used to retry this 3 times although Google said "retry in 4h59m".
    client, fake_sdk, sleeps = make_client([DAILY_QUOTA, ok_response()])
    with pytest.raises(LLMQuotaExhaustedError):
        client.generate_text("hi")
    assert fake_sdk.models.generate_content.call_count == 1
    assert sleeps == []


def test_minute_limit_waits_as_long_as_server_asks():
    client, fake_sdk, sleeps = make_client([MINUTE_LIMIT, ok_response()])
    result = client.generate_text("hi")
    assert result.attempts == 2
    assert sleeps == [12.0]  # Google's retryDelay, not our 2s default


def test_long_server_wait_gives_up_instead_of_sleeping():
    too_long = quota_error("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "300s")
    client, fake_sdk, sleeps = make_client([too_long, ok_response()])
    with pytest.raises(LLMRateLimitError):
        client.generate_text("hi")
    assert sleeps == []  # never blocks for 5 minutes
    assert fake_sdk.models.generate_content.call_count == 1


def test_429_without_details_still_works():
    error = classify_error(api_error(429, "RESOURCE_EXHAUSTED", "Quota exceeded"))
    assert type(error) is LLMRateLimitError
    assert error.retry_after_seconds is None


# ----------------------------------------------------- fallback models ----


def models_called(fake_sdk) -> list[str]:
    return [call.kwargs["model"] for call in fake_sdk.models.generate_content.call_args_list]


def test_daily_quota_switches_to_fallback_model():
    client, fake_sdk, sleeps = make_client(
        [DAILY_QUOTA, ok_response("from fallback", "gemini-lite")], fallbacks=("gemini-lite",)
    )
    result = client.generate_text("hi")
    assert result.text == "from fallback"
    assert result.model_version == "gemini-lite"  # visible which model answered
    assert models_called(fake_sdk) == ["gemini-test", "gemini-lite"]
    assert client.exhausted_models == ["gemini-test"]
    assert sleeps == []


def test_exhausted_model_is_skipped_on_next_call():
    client, fake_sdk, _ = make_client(
        [DAILY_QUOTA, ok_response(), ok_response()], fallbacks=("gemini-lite",)
    )
    client.generate_text("first")
    client.generate_text("second")
    # The primary model is not asked again after it ran out: no wasted request.
    assert models_called(fake_sdk) == ["gemini-test", "gemini-lite", "gemini-lite"]


def test_all_models_exhausted_raises_clearly():
    client, fake_sdk, _ = make_client([DAILY_QUOTA, DAILY_QUOTA], fallbacks=("gemini-lite",))
    with pytest.raises(LLMQuotaExhaustedError):
        client.generate_text("hi")
    with pytest.raises(LLMQuotaExhaustedError, match="every configured model"):
        client.generate_text("again")  # no API call at all now
    assert fake_sdk.models.generate_content.call_count == 2


@pytest.mark.parametrize(
    "error",
    [
        api_error(400, "INVALID_ARGUMENT", "API key not valid.", "API_KEY_INVALID"),
        api_error(404, "NOT_FOUND", "Model not found"),
    ],
)
def test_non_quota_errors_do_not_trigger_fallback(error):
    # Switching models would only hide a configuration mistake.
    client, fake_sdk, _ = make_client([error, ok_response()], fallbacks=("gemini-lite",))
    with pytest.raises((LLMAuthError, LLMRequestError)):
        client.generate_text("hi")
    assert models_called(fake_sdk) == ["gemini-test"]


def test_fallback_models_are_read_from_env(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "GEMINI_API_KEY=abc\nGEMINI_MODEL=m1\nGEMINI_FALLBACK_MODELS= m2, m1 ,m3,m2,\n"
    )
    # primary and duplicates removed, order kept
    assert load_settings(env_file).gemini_fallback_models == ("m2", "m3")


def test_default_fallback_and_disabling_it(tmp_path, clean_env):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=abc\n")
    assert load_settings(env_file).gemini_fallback_models == ("gemini-3.5-flash-lite",)

    env_file.write_text("GEMINI_API_KEY=abc\nGEMINI_FALLBACK_MODELS=\n")
    assert load_settings(env_file).gemini_fallback_models == ()


# ---------------------------------------------------------- live test ----


@pytest.mark.integration
def test_live_gemini_call():
    """Real API call. Needs internet and a valid GEMINI_API_KEY in .env."""
    try:
        settings = load_settings()
    except ConfigError:
        pytest.skip("GEMINI_API_KEY not configured")
    result = GeminiClient(settings).generate_text("Reply with exactly the word: PONG")
    assert "PONG" in result.text.upper()
    assert result.model_version
