"""Keep secrets and very long text out of traces, logs and reports.

Used everywhere text from the outside world (tool errors, search snippets, LLM output)
is stored or shown to the user.
"""

import re

REDACTED = "[REDACTED]"

# Google API keys start with "AIza" and are 39 characters long.
_GOOGLE_API_KEY = re.compile(r"AIza[0-9A-Za-z_\-]{35}")
# Secrets passed as URL/query parameters, e.g. "?key=abc123" or "api_key=abc123".
_SECRET_PARAM = re.compile(r"(?i)\b(api[_-]?key|key|token|password)=([^&\s\"']+)")


def redact_secrets(text: str) -> str:
    """Replace anything that looks like an API key or secret parameter with [REDACTED]."""
    text = _GOOGLE_API_KEY.sub(REDACTED, text)
    return _SECRET_PARAM.sub(lambda match: f"{match.group(1)}={REDACTED}", text)


def short_text(value: object, limit: int = 300) -> str:
    """One line, secrets removed, at most `limit` characters (redact BEFORE cutting)."""
    text = redact_secrets(" ".join(str(value).split()))
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text
