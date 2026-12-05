"""Run logging: one JSON-lines file per agent run, with secrets removed.

- Every record from the "agent.*" loggers goes to logs/run-<time>-<id>.jsonl while the run
  lasts (GeminiClient retries, search failures, recovery decisions, trace events).
- RedactingFilter removes the configured API key value AND anything shaped like a key,
  from the message and from any arguments, before the record is written anywhere.
- Only metadata is logged (goal, steps, errors, counts), not full search results or answers.
- Old run logs are deleted so only the newest KEEP_LOG_FILES remain.
"""

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from agent.config import PROJECT_ROOT
from agent.sanitize import REDACTED, redact_secrets

LOG_DIR = PROJECT_ROOT / "logs"
KEEP_LOG_FILES = 20
AGENT_LOGGER = "agent"
NOISY_LIBRARIES = ("google_genai", "httpx", "httpx2", "primp", "ddgs", "h2", "hickory_net", "hickory_resolver")


class RedactingFilter(logging.Filter):
    """Rewrite each record's message with secrets removed (exact values + key-like patterns)."""

    def __init__(self, secrets: list[str] | None = None):
        super().__init__()
        self.secrets = [s for s in (secrets or []) if s and len(s) >= 8]

    def clean(self, text: str) -> str:
        for secret in self.secrets:
            text = text.replace(secret, REDACTED)
        return redact_secrets(text)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.clean(record.getMessage())
        record.args = None
        if record.exc_info:  # put the (cleaned) traceback into the message instead
            record.msg += "\n" + self.clean(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        for key, value in list(vars(record).items()):
            if key.startswith("ctx_") and isinstance(value, str):
                setattr(record, key, self.clean(value))
        return True


class JsonLinesFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Structured fields are passed as extra={"ctx_<name>": value}.
        entry.update({k[4:]: v for k, v in vars(record).items() if k.startswith("ctx_")})
        return json.dumps(entry, ensure_ascii=False, default=str)


def quiet_noisy_libraries() -> None:
    for name in NOISY_LIBRARIES:
        logging.getLogger(name).setLevel(logging.WARNING)


def setup_console_logging(secrets: list[str] | None = None, level: int = logging.INFO, stream=None) -> None:
    """Human-readable console output for CLI runs (also redacted). stream: default stdout."""
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(logging.Formatter("[log] %(levelname)s %(message)s"))
    handler.addFilter(RedactingFilter(secrets))
    handler.setLevel(level)  # the handler's own level: run_log_file() lowers the "agent" logger to INFO
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    quiet_noisy_libraries()


def prune_old_logs(log_dir: Path, keep: int = KEEP_LOG_FILES) -> int:
    files = sorted(log_dir.glob("run-*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        old.unlink(missing_ok=True)
    return max(0, len(files) - keep)


@contextmanager
def run_log_file(run_id: str, secrets: list[str] | None = None, log_dir: Path = LOG_DIR) -> Iterator[Path]:
    """Send all agent.* log records to a new JSON-lines file for the duration of one run."""
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    path = log_dir / f"run-{stamp}-{run_id}.jsonl"
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(JsonLinesFormatter())
    handler.addFilter(RedactingFilter(secrets))
    handler.setLevel(logging.INFO)

    agent_logger = logging.getLogger(AGENT_LOGGER)
    previous_level = agent_logger.level
    if agent_logger.getEffectiveLevel() > logging.INFO:
        agent_logger.setLevel(logging.INFO)
    agent_logger.addHandler(handler)
    try:
        yield path
    finally:
        agent_logger.removeHandler(handler)
        agent_logger.setLevel(previous_level)
        handler.close()
        prune_old_logs(log_dir)
