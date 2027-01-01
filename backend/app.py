"""Flask REST API entrypoint and application factory for File Interconverter."""

from __future__ import annotations

from collections.abc import Callable
import importlib.util
import logging
import shutil
import time
from typing import Any

from flask import Flask, Response, g, request
from flask_cors import CORS
from flask_limiter import Limiter
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from config import Config, settings
from converters import convert_file, get_formats_payload, merge_files
from errors import error_response, resolve_error
from extensions import (
    ALLOWED_CTX_KEYS as _ALLOWED_CTX_KEYS,
    OPTIONAL_LOG_CTX_KEYS as _OPTIONAL_LOG_CTX_KEYS,
    RuntimeHooks,
    derive_outcome,
    logger,
    record_error_code,
    set_log_ctx,
)
from observability import REQUEST_ID_HEADER, sanitize_request_id, size_bucket
from rate_limit import (
    configure_proxy_fix,
    extract_retry_after_seconds,
    get_client_ip_from_request,
    warn_if_memory_storage,
)
from jobs import JobQueueService
from routes import register_blueprints
from services.processing import build_download_response as build_response
from utilities.filenames import apply_custom_output_name, sanitize_download_filename


def _register_middleware_and_handlers(
    flask_app: Flask,
    app_limiter: Limiter,
) -> Callable[[Exception], tuple[Response, int]]:
    @flask_app.before_request
    def start_request_context() -> None:
        g.req_start = time.perf_counter()
        g.request_id = sanitize_request_id(request.headers.get(REQUEST_ID_HEADER))
        g.log_ctx = {}

    @flask_app.after_request
    def finalize_response_and_log(response: Response) -> Response:
        req_id = getattr(g, "request_id", None) or sanitize_request_id(None)
        response.headers[REQUEST_ID_HEADER] = req_id
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Permissions-Policy", "camera=(), microphone=(), geolocation=()"
        )
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        response.headers.setdefault("Cross-Origin-Resource-Policy", "cross-origin")
        response.headers.setdefault(
            "Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'"
        )
        response.headers.setdefault("Cache-Control", "no-store")
        if request.is_secure:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )

        current = app_limiter.current_limit
        if current is not None:
            response.headers.setdefault("X-RateLimit-Limit", str(current.limit.amount))
            response.headers.setdefault("X-RateLimit-Remaining", str(current.remaining))
            response.headers.setdefault("X-RateLimit-Reset", str(current.reset_at))

        ctx: dict[str, Any] = getattr(g, "log_ctx", None) or {}
        error_code = ctx.get("error_code")
        if error_code is None and response.status_code >= 400 and response.is_json:
            payload = response.get_json(silent=True)
            if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                raw_code = payload["error"].get("code")
                if isinstance(raw_code, str) and raw_code:
                    error_code = resolve_error(raw_code)[0]

        req_start = getattr(g, "req_start", None)
        duration_ms = (
            int((time.perf_counter() - req_start) * 1000)
            if req_start is not None
            else 0
        )
        route = request.url_rule.rule if request.url_rule is not None else "unmatched"
        src = ctx.get("source_format")
        tgt = ctx.get("target_format")
        conversion = f"{src}->{tgt}" if src and tgt else None
        bucket = ctx.get("size_bucket") or size_bucket(request.content_length)
        outcome = derive_outcome(response.status_code, ctx)

        event: dict[str, Any] = {
            "request_id": req_id,
            "route": route,
            "method": request.method,
            "source_format": src,
            "target_format": tgt,
            "conversion": conversion,
            "size_bucket": bucket,
            "duration_ms": duration_ms,
            "status_code": response.status_code,
            "outcome": outcome,
            "error_code": error_code,
        }
        for optional_key in _OPTIONAL_LOG_CTX_KEYS:
            if optional_key in ctx:
                event[optional_key] = ctx[optional_key]

        level = (
            logging.ERROR
            if response.status_code >= 500
            else logging.WARNING
            if response.status_code >= 400
            else logging.INFO
        )
        logger.log(level, "request_completed", extra={"event": event})
        return response

    @flask_app.errorhandler(RequestEntityTooLarge)
    def handle_large_upload(_err: RequestEntityTooLarge) -> tuple[Response, int]:
        record_error_code("FILE_TOO_LARGE")
        return error_response("FILE_TOO_LARGE")

    @flask_app.errorhandler(404)
    def handle_not_found(_err: HTTPException) -> tuple[Response, int]:
        record_error_code("NOT_FOUND")
        return error_response("NOT_FOUND")

    @flask_app.errorhandler(405)
    def handle_method_not_allowed(_err: HTTPException) -> tuple[Response, int]:
        record_error_code("METHOD_NOT_ALLOWED")
        return error_response("METHOD_NOT_ALLOWED")

    @flask_app.errorhandler(429)
    def handle_rate_limit(err: Exception) -> tuple[Response, int]:
        record_error_code("RATE_LIMITED")
        retry_after = extract_retry_after_seconds(err)
        return error_response("RATE_LIMITED", retry_after=retry_after)

    @flask_app.errorhandler(HTTPException)
    def handle_http_exception(err: HTTPException) -> tuple[Response, int]:
        status_code = err.code or 500
        code = "INTERNAL_ERROR" if status_code >= 500 else "VALIDATION_ERROR"
        record_error_code(code)
        return error_response(code, status=status_code)

    @flask_app.errorhandler(Exception)
    def handle_unexpected_exception(err: Exception) -> tuple[Response, int]:
        set_log_ctx(error_code="INTERNAL_ERROR", error_type=type(err).__name__)
        logger.error(
            "unhandled_exception",
            extra={
                "event": {
                    "request_id": getattr(g, "request_id", None),
                    "error_code": "INTERNAL_ERROR",
                    "error_type": type(err).__name__,
                }
            },
        )
        return error_response("INTERNAL_ERROR")

    return handle_unexpected_exception


def create_app(
    config: Config | None = None,
    *,
    runtime_hooks: RuntimeHooks | None = None,
    warn_memory_storage: bool = False,
) -> tuple[Flask, Limiter]:
    """Create and configure a Flask application instance and its rate limiter."""
    active_settings = config or settings
    flask_app = Flask(__name__)
    flask_app.config["MAX_CONTENT_LENGTH"] = active_settings.max_content_length_bytes
    CORS(
        flask_app,
        origins=list(active_settings.allowed_origins),
        methods=["GET", "POST", "OPTIONS"],
        allow_headers=[
            "Content-Type",
            REQUEST_ID_HEADER,
            "X-Job-Token",
            "Idempotency-Key",
        ],
        expose_headers=[
            "Content-Disposition",
            REQUEST_ID_HEADER,
            "Retry-After",
            "X-RateLimit-Limit",
            "X-RateLimit-Remaining",
            "X-RateLimit-Reset",
            "X-Conversion-Warnings",
            "X-Conversion-Fallback",
            "X-Conversion-Editable",
            "X-Original-Size",
            "X-Compressed-Size",
            "X-Size-Reduction-Pct",
            "X-Job-Token",
            "X-Output-Dimensions",
        ],
    )

    configure_proxy_fix(flask_app, active_settings.trusted_proxy_count)
    if warn_memory_storage:
        warn_if_memory_storage(active_settings.ratelimit_storage_uri, logger)

    def _rate_limit_key() -> str:
        return get_client_ip_from_request(request, active_settings.trusted_proxy_count)

    app_limiter = Limiter(
        key_func=_rate_limit_key,
        app=flask_app,
        default_limits=[active_settings.ratelimit_default],
        storage_uri=active_settings.ratelimit_storage_uri,
        headers_enabled=False,
    )
    resolved_hooks = (
        runtime_hooks
        if runtime_hooks is not None
        else RuntimeHooks(get_settings=lambda: active_settings)
    )
    flask_app.extensions["fi_runtime"] = resolved_hooks
    flask_app.extensions["fi_job_service"] = JobQueueService(
        active_settings,
        convert_fn=resolved_hooks.get_convert_file(),
    )
    unexpected_handler = _register_middleware_and_handlers(flask_app, app_limiter)
    flask_app.extensions["fi_unexpected_handler"] = unexpected_handler
    register_blueprints(flask_app, app_limiter, active_settings)
    return flask_app, app_limiter


_MODULE_HOOKS = RuntimeHooks(
    get_settings=lambda: settings,
    get_convert_file=lambda: convert_file,
    get_merge_files=lambda: merge_files,
    get_formats_payload=lambda: get_formats_payload,
)
app, limiter = create_app(
    settings, runtime_hooks=_MODULE_HOOKS, warn_memory_storage=True
)
handle_unexpected_exception = app.extensions["fi_unexpected_handler"]

__all__ = [
    "app",
    "limiter",
    "logger",
    "settings",
    "create_app",
    "convert_file",
    "merge_files",
    "get_formats_payload",
    "apply_custom_output_name",
    "sanitize_download_filename",
    "build_response",
    "handle_unexpected_exception",
    "importlib",
    "shutil",
    "time",
    "_ALLOWED_CTX_KEYS",
    "_OPTIONAL_LOG_CTX_KEYS",
]

if __name__ == "__main__":
    app.run(debug=settings.flask_debug, port=settings.port)
