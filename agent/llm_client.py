"""Gemini LLM client with error classification and bounded retries.

Every other module talks to Gemini through GeminiClient, so all API error
handling lives in this one file.

Quick manual check (from the project root, venv active):
    python -m agent.llm_client "Explain what an AI agent is in one sentence."
"""

import logging
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Generic, TypeVar

import httpx2  # HTTP library used internally by google-genai (a direct dependency)
from google import genai
from google.genai import errors
from pydantic import BaseModel, ValidationError

from agent.config import Settings, load_settings

logger = logging.getLogger(__name__)

RETRY_BASE_DELAY_SECONDS = 2.0  # waits 2s, then 4s, then 8s ...
MAX_RETRY_WAIT_SECONDS = 60.0   # if Google asks us to wait longer than this, give up instead
DEFAULT_MAX_CORRECTIONS = 1     # how many times we ask Gemini to fix invalid structured output

SchemaT = TypeVar("SchemaT", bound=BaseModel)


# ---------------------------------------------------------------- errors ----

class LLMError(Exception):
    """Base class for all LLM errors. `retryable` tells the caller if trying again can help."""

    retryable: bool = False

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds  # wait time suggested by the server, if any


class LLMAuthError(LLMError):
    """Invalid or unauthorized API key. Retrying will not help."""


class LLMRequestError(LLMError):
    """Bad request, e.g. unknown model name (404). Retrying will not help."""


class LLMResponseError(LLMError):
    """The API answered, but with no usable text (e.g. blocked or empty)."""


class LLMOutputValidationError(LLMError):
    """Gemini's structured output stayed invalid even after correction requests."""

    def __init__(self, message: str, validation_errors: list[str]):
        super().__init__(message)
        self.validation_errors = validation_errors


class LLMQuotaExhaustedError(LLMError):
    """Daily free-tier quota is used up (HTTP 429, quota id contains 'PerDay').
    Retrying today will not help; the quota resets at midnight Pacific time."""


class LLMRateLimitError(LLMError):
    """Short-term rate limit exceeded (HTTP 429), e.g. too many requests per minute."""

    retryable = True


class LLMServerError(LLMError):
    """Temporary problem on Google's side (HTTP 5xx)."""

    retryable = True


class LLMTimeoutError(LLMError):
    """The request took longer than the configured timeout."""

    retryable = True


class LLMNetworkError(LLMError):
    """Could not reach the API (no internet, DNS failure, connection dropped)."""

    retryable = True


def _quota_details(exc: errors.APIError) -> tuple[list[dict], float | None]:
    """Read Google's 429 details: quota violations, and the suggested wait ('retryDelay': '17960s').

    Shape verified from a real response:
      {"error": {"details": [
          {"@type": "...QuotaFailure", "violations": [{"quotaId": "GenerateRequestsPerDay...", "quotaValue": "20", ...}]},
          {"@type": "...RetryInfo", "retryDelay": "17960s"}]}}
    """
    violations: list[dict] = []
    retry_after: float | None = None
    body = exc.details if isinstance(exc.details, dict) else {}
    for item in body.get("error", {}).get("details", []) or []:
        if not isinstance(item, dict):
            continue
        violations.extend(v for v in item.get("violations", []) if isinstance(v, dict))
        delay = item.get("retryDelay")
        if isinstance(delay, str) and delay.endswith("s"):
            try:
                retry_after = float(delay[:-1])
            except ValueError:
                pass
    return violations, retry_after


def _classify_429(exc: errors.APIError) -> LLMError:
    violations, retry_after = _quota_details(exc)
    daily = [v for v in violations if "PerDay" in str(v.get("quotaId", ""))]
    if daily:
        violation = daily[0]
        model = violation.get("quotaDimensions", {}).get("model", "this model")
        limit = violation.get("quotaValue", "?")
        wait = f" Google says retry in about {retry_after / 3600:.1f} hours." if retry_after else ""
        return LLMQuotaExhaustedError(
            f"Daily free-tier quota used up for {model} (limit: {limit} requests/day).{wait} "
            "Check usage at https://ai.dev/rate-limit",
            429,
            retry_after,
        )
    return LLMRateLimitError(f"Gemini rate limit exceeded ({exc.status}: {exc.message}).", 429, retry_after)


def classify_error(exc: Exception) -> LLMError:
    """Convert a raw SDK / network exception into one of our LLMError types."""
    if isinstance(exc, errors.APIError):
        code = exc.code
        text = f"{exc.status}: {exc.message}"
        # Verified live: an invalid key returns 400 INVALID_ARGUMENT with reason API_KEY_INVALID,
        # not 401. So we check the message/details as well as the status code.
        if code in (401, 403) or "API_KEY_INVALID" in str(exc.details) or "API key not valid" in str(exc.message):
            return LLMAuthError(f"Gemini rejected the API key ({text}). Check GEMINI_API_KEY in .env.", code)
        if code == 429:
            return _classify_429(exc)
        # Verified live: when our timeout passes, Google's server usually answers first with
        # 504 DEADLINE_EXCEEDED, so this is a timeout, not a broken server.
        if code == 504 or exc.status == "DEADLINE_EXCEEDED":
            return LLMTimeoutError(f"Gemini request exceeded the deadline ({text}).", code)
        if code is not None and code >= 500:
            return LLMServerError(f"Gemini server error ({code} {text}).", code)
        return LLMRequestError(f"Gemini rejected the request ({code} {text}).", code)

    if isinstance(exc, httpx2.TimeoutException):
        return LLMTimeoutError(f"Gemini request timed out ({type(exc).__name__}).")
    if isinstance(exc, httpx2.TransportError):
        return LLMNetworkError(f"Network error while contacting Gemini ({type(exc).__name__}: {exc}).")

    # Anything else is unexpected: do not retry blindly.
    return LLMError(f"Unexpected error from Gemini client ({type(exc).__name__}: {exc}).")


# ---------------------------------------------------------------- client ----

@dataclass
class LLMResponse:
    text: str
    model_version: str | None  # the model that actually answered (may differ from the requested one)
    attempts: int


@dataclass
class StructuredResponse(Generic[SchemaT]):
    data: SchemaT                    # an already-validated Pydantic object
    model_version: str | None
    corrections: int                 # how many times Gemini had to fix its output (0 = first try was valid)
    corrected_errors: list[str] = field(default_factory=list)  # the validation errors that were fixed


def summarize_validation_error(error: ValidationError, limit: int = 8) -> list[str]:
    """Turn a Pydantic error into short lines like 'tasks.2.tool_input: Value error, ...'."""
    lines = []
    for item in error.errors(include_url=False)[:limit]:
        location = ".".join(str(part) for part in item["loc"]) or "(root)"
        lines.append(f"{location}: {item['msg']}")
    return lines


def build_correction_prompt(original_prompt: str, bad_output: str, problems: list[str]) -> str:
    bullet_list = "\n".join(f"- {problem}" for problem in problems)
    return (
        f"{original_prompt}\n\n"
        "IMPORTANT: your previous JSON response failed validation with these errors:\n"
        f"{bullet_list}\n\n"
        f"Previous response (first 3000 characters):\n{bad_output[:3000]}\n\n"
        "Return a corrected JSON object that fixes every error listed above."
    )


class GeminiClient:
    def __init__(
        self,
        settings: Settings,
        sdk_client: Any | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        """`sdk_client` and `sleep` can be replaced in tests, so tests need no internet and no waiting."""
        self.settings = settings
        self._sleep = sleep
        self._client = sdk_client or genai.Client(
            api_key=settings.gemini_api_key,
            # SDK timeout is in MILLISECONDS. The SDK does not retry by default; we retry ourselves.
            http_options={"timeout": settings.llm_timeout_seconds * 1000},
        )
        # Models whose daily quota ran out during this client's lifetime. We skip them
        # instead of wasting a request on each call.
        self.exhausted_models: list[str] = []
        # Every request sent to Gemini (retries and corrections included); used by the run budget.
        self.request_count = 0

    @staticmethod
    def _check_prompt(prompt: Any) -> None:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("Prompt must be a non-empty string.")

    def _call_with_retries(self, prompt: str, config: dict | None = None) -> tuple[Any, int]:
        """One logical Gemini call. Uses the primary model, and switches to the next fallback
        model ONLY when a model's daily quota is used up. Returns (response, attempts)."""
        candidates = [self.settings.gemini_model, *self.settings.gemini_fallback_models]
        available = [model for model in candidates if model not in self.exhausted_models]
        if not available:
            raise LLMQuotaExhaustedError(
                f"Daily quota used up for every configured model: {self.exhausted_models}. "
                "Try again after the quota resets (midnight Pacific time).",
                429,
            )

        for index, model in enumerate(available):
            try:
                return self._call_model_with_retries(model, prompt, config)
            except LLMQuotaExhaustedError:
                self.exhausted_models.append(model)
                if index == len(available) - 1:
                    raise  # no fallback left: report honestly
                logger.warning(
                    "Daily quota used up for %s -> switching to fallback model %s",
                    model, available[index + 1],
                )

        raise AssertionError("unreachable")

    def _call_model_with_retries(self, model: str, prompt: str, config: dict | None) -> tuple[Any, int]:
        """Call ONE model, retrying temporary errors (bounded)."""
        request = {"model": model, "contents": prompt}
        if config is not None:
            request["config"] = config

        max_attempts = self.settings.llm_max_retries + 1
        for attempt in range(1, max_attempts + 1):
            self.request_count += 1
            try:
                response = self._client.models.generate_content(**request)
            except Exception as exc:  # noqa: BLE001 - every error is classified below
                error = classify_error(exc)
                logger.warning(
                    "Gemini attempt %d/%d failed: %s (retryable=%s)",
                    attempt, max_attempts, type(error).__name__, error.retryable,
                )
                if not error.retryable or attempt == max_attempts:
                    raise error from exc
                delay = RETRY_BASE_DELAY_SECONDS * (2 ** (attempt - 1))
                if error.retry_after_seconds:  # the server knows best how long to wait
                    delay = max(delay, error.retry_after_seconds)
                if delay > MAX_RETRY_WAIT_SECONDS:
                    logger.warning("Server asks to wait %.0fs (> %.0fs limit); giving up", delay, MAX_RETRY_WAIT_SECONDS)
                    raise error from exc
                logger.info("Retrying Gemini in %.1fs", delay)
                self._sleep(delay)
                continue
            logger.info("Gemini call succeeded on attempt %d (model=%s)", attempt, response.model_version)
            return response, attempt

        raise AssertionError("unreachable")  # the loop always returns or raises

    def generate_text(self, prompt: str) -> LLMResponse:
        self._check_prompt(prompt)
        response, attempts = self._call_with_retries(prompt)
        text = response.text
        if not text or not text.strip():
            # Usually means the answer was blocked or the model returned nothing.
            raise LLMResponseError("Gemini returned an empty response.")
        return LLMResponse(text=text.strip(), model_version=response.model_version, attempts=attempts)

    def generate_structured(
        self,
        prompt: str,
        schema: type[SchemaT],
        max_corrections: int = DEFAULT_MAX_CORRECTIONS,
        validation_context: dict[str, Any] | None = None,
    ) -> StructuredResponse[SchemaT]:
        """Ask Gemini for JSON matching `schema`, validate it with Pydantic, and request a
        correction (bounded) if it is malformed or breaks a validation rule.

        `validation_context` is passed to Pydantic validators (e.g. the user's original goal,
        so a validator can check that the plan is relevant to it)."""
        self._check_prompt(prompt)
        if max_corrections < 0:
            raise ValueError("max_corrections must be >= 0")

        # Gemini enforces the basic shape (fields, types, enums). Rules like "no circular
        # dependencies" are only checked by our Pydantic validators below.
        config = {"response_mime_type": "application/json", "response_schema": schema}
        current_prompt = prompt
        corrected_errors: list[str] = []

        for correction in range(max_corrections + 1):
            response, _ = self._call_with_retries(current_prompt, config)
            raw_text = response.text or ""
            try:
                # We validate ourselves instead of trusting response.parsed, so we get the exact errors.
                data = schema.model_validate_json(raw_text, context=validation_context)
            except ValidationError as exc:
                problems = summarize_validation_error(exc)
                logger.warning(
                    "Structured output invalid (correction %d/%d): %s",
                    correction, max_corrections, "; ".join(problems),
                )
                if correction == max_corrections:
                    raise LLMOutputValidationError(
                        f"Gemini output did not match {schema.__name__} after "
                        f"{max_corrections} correction request(s): {'; '.join(problems)}",
                        validation_errors=problems,
                    ) from exc
                corrected_errors.extend(problems)
                current_prompt = build_correction_prompt(prompt, raw_text, problems)
                continue

            if correction:
                logger.info("Structured output valid after %d correction(s)", correction)
            return StructuredResponse(
                data=data,
                model_version=response.model_version,
                corrections=correction,
                corrected_errors=corrected_errors,
            )

        raise AssertionError("unreachable")


# ------------------------------------------------------------ manual run ----

def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    logging.getLogger("google_genai").setLevel(logging.WARNING)  # hide SDK's noisy INFO lines
    prompt = " ".join(sys.argv[1:]) or "In one sentence, what is an AI agent?"
    try:
        settings = load_settings()
        client = GeminiClient(settings)
        result = client.generate_text(prompt)
    except Exception as exc:  # show a clean message instead of a long traceback
        print(f"FAILED [{type(exc).__name__}]: {exc}")
        return 1
    print(f"Requested model : {settings.gemini_model}")
    print(f"Answered by     : {result.model_version}")
    print(f"Attempts        : {result.attempts}")
    print(f"Response        : {result.text}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
