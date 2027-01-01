"""Flask REST API entrypoint for stateless file conversions."""

from __future__ import annotations

from io import BytesIO
import importlib.util
import json
import logging
import shutil
import tempfile
import time
from typing import Any
import zipfile

from flask import Flask, Response, g, jsonify, request, send_file
from flask_cors import CORS
from flask_limiter import Limiter
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from config import settings
from converters.pdf import rotate_pdf_pages, strip_pdf_metadata
from converters import (
    ConversionTimeoutError,
    ServiceBusyError,
    conversion_deadline,
    conversion_warnings_context,
    convert_file,
    get_formats_payload,
    merge_files,
    select_pdf_pages,
    validate_conversion_mode,
    validate_image_quality,
    validate_max_dim,
    validate_ocr_lang,
    validate_pdf_rotation,
    validate_page_range_syntax,
)
from errors import error_response, resolve_error
from observability import (
    REQUEST_ID_HEADER,
    configure_json_logging,
    sanitize_request_id,
    size_bucket,
)
from rate_limit import (
    configure_proxy_fix,
    extract_retry_after_seconds,
    get_client_ip_from_request,
    warn_if_memory_storage,
)
from utilities.filenames import (
    RESERVED_ZIP_NAMES,
    apply_custom_output_name,
    sanitize_download_filename,
    unique_filename,
)
from validators import (
    SUPPORTED_FORMATS,
    ValidationError,
    decrypt_pdf_if_encrypted,
    normalize_ext,
    validate_file_content,
)

logger = configure_json_logging(logging.INFO)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = settings.max_content_length_bytes
CORS(
    app,
    origins=list(settings.allowed_origins),
    methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", REQUEST_ID_HEADER],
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
    ],
)

configure_proxy_fix(app, settings.trusted_proxy_count)
warn_if_memory_storage(settings.ratelimit_storage_uri, logger)


def _rate_limit_key() -> str:
    """Return the trusted-proxy-derived client IP for rate limiting."""
    return get_client_ip_from_request(request, settings.trusted_proxy_count)


limiter = Limiter(
    key_func=_rate_limit_key,
    app=app,
    default_limits=[settings.ratelimit_default],
    storage_uri=settings.ratelimit_storage_uri,
    headers_enabled=False,
)

_ALLOWED_CTX_KEYS = {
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
_OPTIONAL_LOG_CTX_KEYS = (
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


def _set_log_ctx(**kwargs: Any) -> None:
    """Store privacy-safe request metadata on flask.g for structured logging."""
    ctx = getattr(g, "log_ctx", None)
    if ctx is None:
        ctx = {}
        g.log_ctx = ctx
    for key, value in kwargs.items():
        if key in _ALLOWED_CTX_KEYS:
            ctx[key] = value


def _record_input_size(num_bytes: int) -> None:
    """Store the coarsened input byte bucket for the current request."""
    _set_log_ctx(size_bucket=size_bucket(num_bytes))


def _record_error_code(code: str) -> None:
    """Record a catalog error code for the current request log line."""
    safe_code, _, _ = resolve_error(code)
    _set_log_ctx(error_code=safe_code)


def _derive_outcome(status_code: int, ctx: dict[str, Any]) -> str:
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


@app.before_request
def start_request_context() -> None:
    """Initialize request ID, timer, and privacy-safe logging metadata."""
    g.req_start = time.perf_counter()
    g.request_id = sanitize_request_id(request.headers.get(REQUEST_ID_HEADER))
    g.log_ctx = {}


@app.after_request
def finalize_response_and_log(response: Response) -> Response:
    """Attach X-Request-ID and X-RateLimit-* headers and emit a JSON log line."""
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

    current = limiter.current_limit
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
        int((time.perf_counter() - req_start) * 1000) if req_start is not None else 0
    )
    # Use the Flask URL rule rather than request.path so filenames or secrets
    # accidentally placed in unmatched URLs are never logged.
    route = request.url_rule.rule if request.url_rule is not None else "unmatched"
    src = ctx.get("source_format")
    tgt = ctx.get("target_format")
    conversion = f"{src}->{tgt}" if src and tgt else None
    bucket = ctx.get("size_bucket") or size_bucket(request.content_length)
    outcome = _derive_outcome(response.status_code, ctx)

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


def _attach_warning_headers(
    resp: Response, warnings: list[dict[str, Any]] | None
) -> None:
    if not warnings:
        return
    compact = json.dumps(warnings[:10], separators=(",", ":"), ensure_ascii=True)
    if len(compact) > 3500:
        compact = json.dumps(warnings[:3], separators=(",", ":"), ensure_ascii=True)
    resp.headers["X-Conversion-Warnings"] = compact
    if any(bool(item.get("fallback_used")) for item in warnings):
        resp.headers["X-Conversion-Fallback"] = "true"
    editable_flags = [
        item["editable"] for item in warnings if isinstance(item.get("editable"), bool)
    ]
    if editable_flags:
        resp.headers["X-Conversion-Editable"] = (
            "false" if False in editable_flags else "true"
        )


def build_response(
    data: bytes,
    filename: str,
    mimetype: str,
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> Response:
    """Build a download response with sanitized Content-Disposition and safety headers."""
    safe_name = sanitize_download_filename(filename)
    resp = send_file(
        BytesIO(data),
        mimetype=mimetype,
        as_attachment=True,
        download_name=safe_name,
    )
    resp.headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    _attach_warning_headers(resp, warnings)
    return resp


def _read_bounded_bytes(file_storage: FileStorage, max_bytes: int) -> bytes:
    """Read up to max_bytes + 1 from an uploaded stream to enforce caps early."""
    return file_storage.read(max_bytes + 1)


def _parse_bool_flag(raw: str | None) -> bool:
    """Parse an optional boolean form flag ('true', '1', 'yes', 'on')."""
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _parse_and_validate_upload(
    file_storage: FileStorage,
    pre_read_bytes: bytes | None = None,
    *,
    record_size: bool = False,
    password: str | None = None,
) -> tuple[bytes, str, str]:
    """Read, validate, and decrypt (when PDF) an uploaded FileStorage object."""
    if not file_storage.filename or "." not in file_storage.filename:
        raise ValidationError("Invalid filename.", code="CONTENT_MISMATCH")
    base_name, raw_ext = file_storage.filename.rsplit(".", 1)
    file_bytes = (
        pre_read_bytes
        if pre_read_bytes is not None
        else _read_bounded_bytes(file_storage, settings.max_file_size_bytes)
    )
    if record_size:
        _record_input_size(len(file_bytes))
    source = validate_file_content(file_bytes, raw_ext, password=password)
    if source == "pdf":
        file_bytes = decrypt_pdf_if_encrypted(file_bytes, password=password)
    return file_bytes, source, base_name


def _read_multi_uploads(
    files: list[FileStorage],
) -> tuple[list[tuple[FileStorage, bytes]], bool, int]:
    """Read multiple uploads while enforcing the combined byte budget.

    Returns ``(entries, exceeded_total_cap, total_bytes_read)``.
    """
    entries: list[tuple[FileStorage, bytes]] = []
    total_bytes = 0
    for f in files:
        chunk = _read_bounded_bytes(f, settings.max_file_size_bytes)
        total_bytes += len(chunk)
        if total_bytes > settings.max_batch_total_bytes:
            return [], True, total_bytes
        entries.append((f, chunk))
    return entries, False, total_bytes


def _make_manifest_item(
    index: int,
    input_name: str,
    source_format: str | None,
    output_file: str | None,
    status: str,
    error_code: str | None = None,
    message: str | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Create a structured batch manifest entry."""
    safe_code = None
    safe_message = message
    if error_code is not None:
        safe_code, _, safe_message = resolve_error(error_code, message)
    return {
        "index": index,
        "input_name": input_name,
        "source_format": source_format,
        "output_file": output_file,
        "status": status,
        "error_code": safe_code,
        "message": safe_message,
        "warnings": list(warnings) if warnings else [],
    }


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(_err: RequestEntityTooLarge) -> tuple[Response, int]:
    """Return 413 JSON response when the request payload exceeds limits."""
    _record_error_code("FILE_TOO_LARGE")
    return error_response("FILE_TOO_LARGE")


@app.errorhandler(404)
def handle_not_found(_err: HTTPException) -> tuple[Response, int]:
    """Return 404 JSON response for unknown routes."""
    _record_error_code("NOT_FOUND")
    return error_response("NOT_FOUND")


@app.errorhandler(405)
def handle_method_not_allowed(_err: HTTPException) -> tuple[Response, int]:
    """Return 405 JSON response for disallowed HTTP methods."""
    _record_error_code("METHOD_NOT_ALLOWED")
    return error_response("METHOD_NOT_ALLOWED")


@app.errorhandler(429)
def handle_rate_limit(err: Exception) -> tuple[Response, int]:
    """Return 429 JSON response with Retry-After when a client exceeds rate limits."""
    _record_error_code("RATE_LIMITED")
    retry_after = extract_retry_after_seconds(err)
    return error_response("RATE_LIMITED", retry_after=retry_after)


@app.errorhandler(HTTPException)
def handle_http_exception(err: HTTPException) -> tuple[Response, int]:
    """Return safe JSON envelope for any other Werkzeug HTTP exception."""
    status_code = err.code or 500
    code = "INTERNAL_ERROR" if status_code >= 500 else "VALIDATION_ERROR"
    _record_error_code(code)
    return error_response(code, status=status_code)


@app.errorhandler(Exception)
def handle_unexpected_exception(err: Exception) -> tuple[Response, int]:
    """Return safe 500 JSON envelope without leaking raw exception details."""
    _set_log_ctx(error_code="INTERNAL_ERROR", error_type=type(err).__name__)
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


def _check_readiness() -> dict[str, Any]:
    """Check enabled conversion engines without exposing system paths or versions."""
    checks: dict[str, bool] = {}
    if settings.feature_libreoffice:
        checks["libreoffice"] = shutil.which("soffice") is not None
    if settings.feature_ocr:
        checks["ocr"] = shutil.which("tesseract") is not None
    if settings.feature_pdf2docx:
        checks["pdf2docx"] = importlib.util.find_spec("pdf2docx") is not None
    is_ready = all(checks.values())
    return {"status": "ready" if is_ready else "degraded", "checks": checks}


@app.route("/health", methods=["GET"])
@limiter.exempt
def health() -> Response:
    """Return service liveness status."""
    return jsonify({"status": "ok"})


@app.route("/ready", methods=["GET"])
@limiter.exempt
def ready() -> tuple[Response, int]:
    """Return readiness status based on enabled conversion engine availability."""
    payload = _check_readiness()
    status_code = 200 if payload["status"] == "ready" else 503
    return jsonify(payload), status_code


@app.route("/formats", methods=["GET"])
@limiter.limit(settings.ratelimit_formats)
def formats() -> Response:
    """Return supported conversion matrix, lossy warnings, limits, and feature flags."""
    return jsonify(get_formats_payload())


@app.route("/convert", methods=["POST"])
@limiter.limit(settings.ratelimit_convert)
def convert() -> Response | tuple[Response, int]:
    """Validate and convert a single uploaded file into the target format."""
    if "file" not in request.files:
        _record_error_code("VALIDATION_ERROR")
        return error_response("VALIDATION_ERROR", "No file uploaded.")

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        _record_error_code("UNSUPPORTED_FORMAT")
        return error_response("UNSUPPORTED_FORMAT", "Unsupported target format.")
    _set_log_ctx(target_format=target)

    try:
        mode = validate_conversion_mode(request.form.get("mode"))
        quality = validate_image_quality(request.form.get("quality"))
        ocr_lang = validate_ocr_lang(request.form.get("ocr_lang"))
        max_dim = validate_max_dim(request.form.get("max_dim"))
        strip_metadata = _parse_bool_flag(request.form.get("strip_metadata"))
        rotate = validate_pdf_rotation(request.form.get("rotate"))
        custom_output = request.form.get("output_name")
        _set_log_ctx(
            mode=mode,
            quality=quality,
            ocr_lang=ocr_lang,
            max_dim=max_dim,
            strip_metadata=strip_metadata,
            rotate=rotate,
        )
        page_range = validate_page_range_syntax(request.form.get("page_range"))
        pdf_password = request.form.get("password") or None
        file_bytes, source, base_name = _parse_and_validate_upload(
            request.files["file"], record_size=True, password=pdf_password
        )
        _set_log_ctx(source_format=source)
        if page_range is not None:
            if source != "pdf":
                raise ValidationError(
                    "Page range selection is only supported for PDF files.",
                    code="VALIDATION_ERROR",
                )
            file_bytes = select_pdf_pages(file_bytes, page_range)
        with conversion_warnings_context() as conv_warnings:
            data, download_name, mimetype = convert_file(
                file_bytes,
                source,
                target,
                base_name,
                mode=mode,
                quality=quality,
                ocr_lang=ocr_lang,
                max_dim=max_dim,
            )
        if target == "pdf" and rotate is not None:
            data = rotate_pdf_pages(data, rotate)
        if target == "pdf" and strip_metadata:
            data = strip_pdf_metadata(data)
        download_name = apply_custom_output_name(download_name, custom_output)
        return build_response(data, download_name, mimetype, warnings=conv_warnings)
    except ValidationError as exc:
        _record_error_code(exc.code)
        return error_response(exc.code, str(exc))
    except ServiceBusyError as exc:
        _record_error_code("SERVICE_BUSY")
        return error_response("SERVICE_BUSY", retry_after=exc.retry_after)
    except ConversionTimeoutError:
        _record_error_code("TIMEOUT")
        return error_response("TIMEOUT")
    except Exception as exc:
        _set_log_ctx(error_code="CONVERSION_FAILED", error_type=type(exc).__name__)
        return error_response("CONVERSION_FAILED")


@app.route("/convert-batch", methods=["POST"])
@limiter.limit(settings.ratelimit_batch)
def convert_batch() -> Response | tuple[Response, int]:
    """Convert multiple files into a ZIP with successful outputs and manifest.json."""
    files = request.files.getlist("files")
    if not files:
        _record_error_code("VALIDATION_ERROR")
        return error_response("VALIDATION_ERROR", "No files uploaded.")
    if len(files) > settings.max_batch_files:
        _record_error_code("VALIDATION_ERROR")
        return error_response(
            "VALIDATION_ERROR",
            f"Maximum {settings.max_batch_files} files allowed per batch.",
        )

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        _record_error_code("UNSUPPORTED_FORMAT")
        return error_response("UNSUPPORTED_FORMAT", "Unsupported target format.")
    try:
        mode = validate_conversion_mode(request.form.get("mode"))
        quality = validate_image_quality(request.form.get("quality"))
        ocr_lang = validate_ocr_lang(request.form.get("ocr_lang"))
        max_dim = validate_max_dim(request.form.get("max_dim"))
        strip_metadata = _parse_bool_flag(request.form.get("strip_metadata"))
        rotate = validate_pdf_rotation(request.form.get("rotate"))
    except ValidationError as exc:
        _record_error_code(exc.code)
        return error_response(exc.code, str(exc))
    custom_output = request.form.get("output_name")
    if (request.form.get("page_range") or "").strip():
        _record_error_code("VALIDATION_ERROR")
        return error_response(
            "VALIDATION_ERROR",
            "Page range selection is only supported for single PDF conversions.",
        )
    _set_log_ctx(
        target_format=target,
        file_count=len(files),
        mode=mode,
        quality=quality,
        ocr_lang=ocr_lang,
        max_dim=max_dim,
        strip_metadata=strip_metadata,
        rotate=rotate,
    )

    uploads, exceeded, total_bytes = _read_multi_uploads(files)
    _record_input_size(total_bytes)
    if exceeded:
        _record_error_code("FILE_TOO_LARGE")
        return error_response(
            "FILE_TOO_LARGE",
            f"Total upload exceeds the {settings.max_batch_total_mb} MB batch limit.",
        )

    pdf_password = request.form.get("password") or None
    deadline = time.monotonic() + settings.batch_budget_sec
    manifest_items: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    succeeded = 0
    failed = 0
    used_names: set[str] = {name.casefold() for name in RESERVED_ZIP_NAMES}
    warning_count = 0
    zip_spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)

    try:
        with (
            conversion_deadline(deadline),
            zipfile.ZipFile(zip_spool, "w", zipfile.ZIP_DEFLATED) as zf,
        ):
            for idx, (file_storage, raw_bytes) in enumerate(uploads, 1):
                safe_input = sanitize_download_filename(
                    file_storage.filename or "", fallback=f"file_{idx}"
                )
                if time.monotonic() >= deadline:
                    failed += 1
                    manifest_items.append(
                        _make_manifest_item(
                            idx,
                            safe_input,
                            None,
                            None,
                            "error",
                            "TIMEOUT",
                            "Batch time budget exceeded.",
                        )
                    )
                    continue

                source: str | None = None
                try:
                    file_bytes, source, base_name = _parse_and_validate_upload(
                        file_storage, pre_read_bytes=raw_bytes, password=pdf_password
                    )
                    seen_sources.add(source)
                    with conversion_warnings_context() as item_warnings:
                        data, out_name, _ = convert_file(
                            file_bytes,
                            source,
                            target,
                            base_name,
                            mode=mode,
                            quality=quality,
                            ocr_lang=ocr_lang,
                            max_dim=max_dim,
                        )
                    if target == "pdf" and rotate is not None:
                        data = rotate_pdf_pages(data, rotate)
                    if target == "pdf" and strip_metadata:
                        data = strip_pdf_metadata(data)
                    safe_out = unique_filename(
                        out_name,
                        used_names,
                        fallback=f"file_{idx}",
                        reserved=RESERVED_ZIP_NAMES,
                        allow_unicode=True,
                    )
                    zf.writestr(safe_out, data)
                    succeeded += 1
                    warning_count += len(item_warnings)
                    manifest_items.append(
                        _make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            safe_out,
                            "ok",
                            warnings=item_warnings,
                        )
                    )
                except ValidationError as exc:
                    failed += 1
                    manifest_items.append(
                        _make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            None,
                            "error",
                            exc.code,
                            str(exc),
                        )
                    )
                except ServiceBusyError:
                    failed += 1
                    manifest_items.append(
                        _make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            None,
                            "error",
                            "SERVICE_BUSY",
                        )
                    )
                except ConversionTimeoutError:
                    failed += 1
                    manifest_items.append(
                        _make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            None,
                            "error",
                            "TIMEOUT",
                        )
                    )
                except Exception as exc:
                    failed += 1
                    _set_log_ctx(error_type=type(exc).__name__)
                    manifest_items.append(
                        _make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            None,
                            "error",
                            "CONVERSION_FAILED",
                        )
                    )

            manifest = {
                "target_format": target,
                "total": len(uploads),
                "succeeded": succeeded,
                "failed": failed,
                "warning_count": warning_count,
                "items": manifest_items,
            }
            zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

        zip_spool.seek(0)
        zip_bytes = zip_spool.read()
    finally:
        zip_spool.close()

    batch_source = (
        next(iter(seen_sources))
        if len(seen_sources) == 1
        else ("mixed" if seen_sources else None)
    )
    _set_log_ctx(
        source_format=batch_source,
        succeeded=succeeded,
        failed=failed,
        outcome="ok" if failed == 0 else "partial_error",
    )
    zip_name = apply_custom_output_name(f"converted_{target}s.zip", custom_output)
    return build_response(zip_bytes, zip_name, "application/zip")


@app.route("/merge", methods=["POST"])
@limiter.limit(settings.ratelimit_merge)
def merge() -> Response | tuple[Response, int]:
    """Validate and merge 2..MAX_BATCH_FILES files into a single target output."""
    files = request.files.getlist("files")
    if len(files) < 2:
        _record_error_code("VALIDATION_ERROR")
        return error_response("VALIDATION_ERROR", "Upload at least 2 files to merge.")
    if len(files) > settings.max_batch_files:
        _record_error_code("VALIDATION_ERROR")
        return error_response(
            "VALIDATION_ERROR",
            f"Maximum {settings.max_batch_files} files allowed per merge.",
        )

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        _record_error_code("UNSUPPORTED_FORMAT")
        return error_response("UNSUPPORTED_FORMAT", "Unsupported target format.")
    try:
        mode = validate_conversion_mode(request.form.get("mode"))
        quality = validate_image_quality(request.form.get("quality"))
        ocr_lang = validate_ocr_lang(request.form.get("ocr_lang"))
        max_dim = validate_max_dim(request.form.get("max_dim"))
        strip_metadata = _parse_bool_flag(request.form.get("strip_metadata"))
        rotate = validate_pdf_rotation(request.form.get("rotate"))
    except ValidationError as exc:
        _record_error_code(exc.code)
        return error_response(exc.code, str(exc))
    custom_output = request.form.get("output_name")
    if (request.form.get("page_range") or "").strip():
        _record_error_code("VALIDATION_ERROR")
        return error_response(
            "VALIDATION_ERROR",
            "Page range selection is only supported for single PDF conversions.",
        )
    _set_log_ctx(
        target_format=target,
        file_count=len(files),
        mode=mode,
        quality=quality,
        ocr_lang=ocr_lang,
        max_dim=max_dim,
        strip_metadata=strip_metadata,
        rotate=rotate,
    )

    uploads, exceeded, total_bytes = _read_multi_uploads(files)
    _record_input_size(total_bytes)
    if exceeded:
        _record_error_code("FILE_TOO_LARGE")
        return error_response(
            "FILE_TOO_LARGE",
            f"Total upload exceeds the {settings.max_batch_total_mb} MB merge limit.",
        )

    pdf_password = request.form.get("password") or None
    deadline = time.monotonic() + settings.merge_budget_sec
    try:
        with conversion_deadline(deadline):
            validated = [
                _parse_and_validate_upload(
                    f, pre_read_bytes=raw_bytes, password=pdf_password
                )
                for f, raw_bytes in uploads
            ]
            sources = {src for _, src, _ in validated}
            merge_source = next(iter(sources)) if len(sources) == 1 else "mixed"
            _set_log_ctx(source_format=merge_source)
            with conversion_warnings_context() as merge_warnings:
                data, download_name, mimetype = merge_files(
                    validated,
                    target,
                    mode=mode,
                    quality=quality,
                    ocr_lang=ocr_lang,
                    max_dim=max_dim,
                )
        if target == "pdf" and rotate is not None:
            data = rotate_pdf_pages(data, rotate)
        if target == "pdf" and strip_metadata:
            data = strip_pdf_metadata(data)
        download_name = apply_custom_output_name(download_name, custom_output)
        return build_response(data, download_name, mimetype, warnings=merge_warnings)
    except ValidationError as exc:
        _record_error_code(exc.code)
        return error_response(exc.code, str(exc))
    except ServiceBusyError as exc:
        _record_error_code("SERVICE_BUSY")
        return error_response("SERVICE_BUSY", retry_after=exc.retry_after)
    except ConversionTimeoutError:
        _record_error_code("TIMEOUT")
        return error_response("TIMEOUT")
    except Exception as exc:
        _set_log_ctx(error_code="CONVERSION_FAILED", error_type=type(exc).__name__)
        return error_response("CONVERSION_FAILED")


if __name__ == "__main__":
    app.run(debug=settings.flask_debug, port=settings.port)
