"""Structured JSON logging, request IDs, and privacy-safe size buckets."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import re
from typing import Any
import uuid

APP_LOGGER_NAME = "file-interconverter"
REQUEST_ID_HEADER = "X-Request-ID"
_SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

_EVENT_KEYS = (
    "request_id",
    "route",
    "method",
    "source_format",
    "target_format",
    "conversion",
    "size_bucket",
    "duration_ms",
    "status_code",
    "outcome",
    "error_code",
    "error_type",
    "file_count",
    "succeeded",
    "failed",
    "mode",
    "quality",
    "ocr_lang",
    "max_dim",
    "strip_metadata",
    "rotate",
)


def sanitize_request_id(raw: str | None) -> str:
    """Return a validated client request ID or generate a fresh random UUID hex."""
    if raw:
        candidate = raw.strip()
        if _SAFE_REQUEST_ID_RE.match(candidate):
            return candidate
    return uuid.uuid4().hex


def size_bucket(num_bytes: int | None) -> str:
    """Bucket a byte count into a coarse privacy-safe label."""
    if num_bytes is None or num_bytes < 0:
        return "none"
    if num_bytes == 0:
        return "0B"
    if num_bytes < 1024:
        return "<1KB"
    if num_bytes < 100 * 1024:
        return "1KB-100KB"
    if num_bytes < 1024 * 1024:
        return "100KB-1MB"
    if num_bytes < 5 * 1024 * 1024:
        return "1MB-5MB"
    if num_bytes < 15 * 1024 * 1024:
        return "5MB-15MB"
    return ">15MB"


class JsonLogFormatter(logging.Formatter):
    """Format log records as single-line JSON without raw tracebacks or secrets."""

    def format(self, record: logging.LogRecord) -> str:
        """Serialize a LogRecord into a structured JSON object."""
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat()
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        event = getattr(record, "event", None)
        if isinstance(event, dict):
            for key in _EVENT_KEYS:
                if key in event:
                    payload[key] = event[key]

        # Emit only the exception class name, never raw exception text/tracebacks
        # that might contain filenames, extracted text, or credentials.
        if record.exc_info and record.exc_info[0] is not None:
            payload.setdefault("error_type", record.exc_info[0].__name__)

        return json.dumps(payload, separators=(",", ":"), ensure_ascii=True)


def configure_json_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure the application logger and root stream handler for JSON logs."""
    app_logger = logging.getLogger(APP_LOGGER_NAME)
    app_logger.setLevel(level)

    root = logging.getLogger()
    if not root.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(JsonLogFormatter())
        root.addHandler(handler)
    else:
        for handler in root.handlers:
            if type(handler) is logging.StreamHandler:
                handler.setFormatter(JsonLogFormatter())

    if root.level == logging.NOTSET or root.level > level:
        root.setLevel(level)

    return app_logger
