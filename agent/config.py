"""Application settings loaded from the .env file.

Secrets (the API key) are read only here and are never printed or logged.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"

PLACEHOLDER_KEY = "your_api_key_here"

# Verified on 2026-12-05 with a live call: "gemini-3.5-flash" is silently served by
# "gemini-3.6-flash", and "gemini-2.5-flash" returns 404 for new users.
DEFAULT_MODEL = "gemini-3.6-flash"
# Free tier: gemini-3.6-flash allows only 20 requests/day (seen in a real 429 on 2026-12-05).
# Quotas are per model, so when the primary model's DAILY quota is used up we switch to these,
# in order. The switch is logged and visible in the response's model_version (never silent).
DEFAULT_FALLBACK_MODELS = ("gemini-3.5-flash-lite",)
DEFAULT_TIMEOUT_SECONDS = 60
# Verified live: the SDK also sends the timeout to Google as a server deadline, and
# Gemini rejects deadlines below 10s with "400 INVALID_ARGUMENT ... Minimum allowed deadline is 10s".
MIN_TIMEOUT_SECONDS = 10
DEFAULT_MAX_RETRIES = 2  # retries AFTER the first attempt -> max 3 attempts in total

# Web search (DDGS). User decision 2026-12-05: "auto" (DDGS metasearch: DuckDuckGo plus other
# engines such as Yahoo, Startpage, Mojeek, Wikipedia), because the DuckDuckGo-only backend
# returned HTTP 202 (bot challenge) and 0 results in a live test. Set SEARCH_BACKEND to change it.
DEFAULT_SEARCH_BACKEND = "auto"
DEFAULT_SEARCH_MAX_RESULTS = 5
MAX_SEARCH_RESULTS = 10  # keeps evidence (and the LLM prompt) small
DEFAULT_SEARCH_TIMEOUT_SECONDS = 10

# Limits for ONE agent run (checked before every step; see agent/limits.py).
DEFAULT_MAX_RUN_SECONDS = 300
DEFAULT_MAX_TOOL_CALLS = 20
DEFAULT_MAX_LLM_REQUESTS = 15   # free tier: ~20 requests/day per model, so keep runs small


class ConfigError(Exception):
    """Raised when required configuration is missing or invalid."""


@dataclass(frozen=True)
class Settings:
    # repr=False -> the key never appears if Settings is printed or logged.
    gemini_api_key: str = field(repr=False)
    gemini_model: str = DEFAULT_MODEL
    llm_timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS
    llm_max_retries: int = DEFAULT_MAX_RETRIES
    # Empty by default here; load_settings() fills in DEFAULT_FALLBACK_MODELS.
    gemini_fallback_models: tuple[str, ...] = ()
    search_backend: str = DEFAULT_SEARCH_BACKEND
    search_max_results: int = DEFAULT_SEARCH_MAX_RESULTS
    search_timeout_seconds: int = DEFAULT_SEARCH_TIMEOUT_SECONDS
    max_run_seconds: int = DEFAULT_MAX_RUN_SECONDS
    max_tool_calls: int = DEFAULT_MAX_TOOL_CALLS
    max_llm_requests: int = DEFAULT_MAX_LLM_REQUESTS


def _read_model_list(name: str, default: tuple[str, ...], primary: str) -> tuple[str, ...]:
    """Comma-separated list. Unset -> default. Set but empty -> no fallback."""
    raw = os.getenv(name)
    names = default if raw is None else tuple(part.strip() for part in raw.split(","))
    unique: list[str] = []
    for model in names:
        if model and model != primary and model not in unique:
            unique.append(model)
    return tuple(unique)


def _read_int(name: str, default: int, minimum: int, maximum: int | None = None) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise ConfigError(f"{name} must be <= {maximum}, got {value}")
    return value


def load_settings(env_file: Path = ENV_FILE) -> Settings:
    """Load settings from env_file (explicit path) and environment variables."""
    # Explicit path: find_dotenv() fails when code runs from stdin or some IDE runners.
    load_dotenv(env_file)

    api_key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not api_key or api_key == PLACEHOLDER_KEY:
        raise ConfigError(
            "GEMINI_API_KEY is not set. Copy .env.example to .env and add your key "
            "from https://aistudio.google.com/apikey"
        )

    model = (os.getenv("GEMINI_MODEL") or DEFAULT_MODEL).strip()
    return Settings(
        gemini_api_key=api_key,
        gemini_model=model,
        llm_timeout_seconds=_read_int("LLM_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS, minimum=MIN_TIMEOUT_SECONDS),
        llm_max_retries=_read_int("LLM_MAX_RETRIES", DEFAULT_MAX_RETRIES, minimum=0),
        gemini_fallback_models=_read_model_list("GEMINI_FALLBACK_MODELS", DEFAULT_FALLBACK_MODELS, model),
        search_backend=(os.getenv("SEARCH_BACKEND") or DEFAULT_SEARCH_BACKEND).strip(),
        search_max_results=_read_int(
            "SEARCH_MAX_RESULTS", DEFAULT_SEARCH_MAX_RESULTS, minimum=1, maximum=MAX_SEARCH_RESULTS
        ),
        search_timeout_seconds=_read_int("SEARCH_TIMEOUT_SECONDS", DEFAULT_SEARCH_TIMEOUT_SECONDS, minimum=1),
        max_run_seconds=_read_int("AGENT_MAX_SECONDS", DEFAULT_MAX_RUN_SECONDS, minimum=10),
        max_tool_calls=_read_int("AGENT_MAX_TOOL_CALLS", DEFAULT_MAX_TOOL_CALLS, minimum=1),
        max_llm_requests=_read_int("AGENT_MAX_LLM_REQUESTS", DEFAULT_MAX_LLM_REQUESTS, minimum=1),
    )
