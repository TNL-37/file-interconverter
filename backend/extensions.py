"""Shared runtime context, structured log helpers, and dependency hooks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from flask import current_app, g, has_app_context

from config import Config, settings as default_settings
from converters import convert_file as default_convert_file
from converters import get_formats_payload as default_get_formats_payload
from converters import merge_files as default_merge_files
from errors import resolve_error
from observability import configure_json_logging, size_bucket

logger = configure_json_logging(logging.INFO)

ALLOWED_CTX_KEYS: set[str] = {
    "source_format",
    "target_format",
    "size_bucket",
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
}
OPTIONAL_LOG_CTX_KEYS: tuple[str, ...] = (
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


def set_log_ctx(**kwargs: Any) -> None:
    """Store privacy-safe request metadata on flask.g for structured logging."""
    if not has_app_context():
        return
    ctx = getattr(g, "log_ctx", None)
    if ctx is None:
        ctx = {}
        g.log_ctx = ctx
    for key, value in kwargs.items():
        if key in ALLOWED_CTX_KEYS:
            ctx[key] = value


def record_input_size(num_bytes: int) -> None:
    """Store the coarsened input byte bucket for the current request."""
    set_log_ctx(size_bucket=size_bucket(num_bytes))


def record_error_code(code: str) -> None:
    """Record a catalog error code for the current request log line."""
    safe_code, _, _ = resolve_error(code)
    set_log_ctx(error_code=safe_code)


def derive_outcome(status_code: int, ctx: dict[str, Any]) -> str:
    """Map an HTTP status code or explicit context override to a log outcome."""
    explicit = ctx.get("outcome")
    if isinstance(explicit, str) and explicit:
        return explicit
    if status_code < 400:
        return "ok"
    if status_code == 429:
        return "rate_limited"
    if status_code == 503:
        return "busy"
    if status_code == 504:
        return "timeout"
    return "error"


def _default_get_settings() -> Config:
    return default_settings


def _default_get_convert_file() -> Callable[..., tuple[bytes, str, str]]:
    return default_convert_file


def _default_get_merge_files() -> Callable[..., tuple[bytes, str, str]]:
    return default_merge_files


def _default_get_formats_payload() -> Callable[[], dict[str, Any]]:
    return default_get_formats_payload


@dataclass(frozen=True)
class RuntimeHooks:
    """Indirection layer decoupling blueprints from module-level singletons."""

    get_settings: Callable[[], Config] = _default_get_settings
    get_convert_file: Callable[[], Callable[..., tuple[bytes, str, str]]] = (
        _default_get_convert_file
    )
    get_merge_files: Callable[[], Callable[..., tuple[bytes, str, str]]] = (
        _default_get_merge_files
    )
    get_formats_payload: Callable[[], Callable[[], dict[str, Any]]] = (
        _default_get_formats_payload
    )


DEFAULT_RUNTIME_HOOKS = RuntimeHooks()


def get_runtime_hooks() -> RuntimeHooks:
    """Return active RuntimeHooks bound to the current Flask application."""
    hooks = current_app.extensions.get("fi_runtime")
    if isinstance(hooks, RuntimeHooks):
        return hooks
    return DEFAULT_RUNTIME_HOOKS
