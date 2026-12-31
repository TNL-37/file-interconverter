"""Flask REST API entrypoint for stateless file conversions."""

from __future__ import annotations

from io import BytesIO
import json
import logging
import re
import time
from typing import Any
import zipfile

from flask import Flask, Response, jsonify, request, send_file
from flask_cors import CORS
from flask_limiter import Limiter
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import RequestEntityTooLarge

from config import settings
from converters import (
    ConversionTimeoutError,
    ServiceBusyError,
    conversion_deadline,
    convert_file,
    get_formats_payload,
    merge_files,
)
from rate_limit import (
    configure_proxy_fix,
    extract_retry_after_seconds,
    get_client_ip_from_request,
    warn_if_memory_storage,
)
from validators import (
    SUPPORTED_FORMATS,
    ValidationError,
    normalize_ext,
    validate_file_content,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("file-interconverter")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = settings.max_content_length_bytes
CORS(app, origins=list(settings.allowed_origins))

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


@app.after_request
def attach_rate_limit_headers(response: Response) -> Response:
    """Attach X-RateLimit-* headers without overwriting Retry-After on 200/503."""
    current = limiter.current_limit
    if current is not None:
        response.headers.setdefault("X-RateLimit-Limit", str(current.limit.amount))
        response.headers.setdefault("X-RateLimit-Remaining", str(current.remaining))
        response.headers.setdefault("X-RateLimit-Reset", str(current.reset_at))
    return response


_UNSAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_-]+")
_UNSAFE_EXT_RE = re.compile(r"[^A-Za-z0-9]+")


def sanitize_download_filename(filename: str, fallback: str = "output") -> str:
    """Return a safe ASCII filename free of path separators and header controls."""
    cleaned = filename.replace("\\", "/").split("/")[-1]
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "_", cleaned).strip()
    if "." in cleaned:
        raw_stem, raw_ext = cleaned.rsplit(".", 1)
    else:
        raw_stem, raw_ext = cleaned, ""

    safe_stem = _UNSAFE_STEM_RE.sub("_", raw_stem).strip("._-")[:100]
    safe_ext = _UNSAFE_EXT_RE.sub("", raw_ext.lower())[:16]
    if not safe_stem:
        safe_stem = fallback
    return f"{safe_stem}.{safe_ext}" if safe_ext else safe_stem


def build_response(data: bytes, filename: str, mimetype: str) -> Response:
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
    return resp


def _busy_response(exc: ServiceBusyError) -> tuple[Response, int]:
    """Return a 503 JSON response with Retry-After when converters are saturated."""
    resp = jsonify({"error": str(exc), "code": "SERVICE_BUSY"})
    resp.headers["Retry-After"] = str(exc.retry_after)
    return resp, 503


def _read_bounded_bytes(file_storage: FileStorage, max_bytes: int) -> bytes:
    """Read up to max_bytes + 1 from an uploaded stream to enforce caps early."""
    return file_storage.read(max_bytes + 1)


def _parse_and_validate_upload(
    file_storage: FileStorage,
    pre_read_bytes: bytes | None = None,
) -> tuple[bytes, str, str]:
    """Read and validate an uploaded FileStorage object."""
    if not file_storage.filename or "." not in file_storage.filename:
        raise ValidationError("Invalid filename.", code="CONTENT_MISMATCH")
    base_name, raw_ext = file_storage.filename.rsplit(".", 1)
    file_bytes = (
        pre_read_bytes
        if pre_read_bytes is not None
        else _read_bounded_bytes(file_storage, settings.max_file_size_bytes)
    )
    source = validate_file_content(file_bytes, raw_ext)
    return file_bytes, source, base_name


def _read_multi_uploads(
    files: list[FileStorage],
) -> tuple[list[tuple[FileStorage, bytes]], bool]:
    """Read multiple uploads while enforcing the combined byte budget.

    Returns ``(entries, exceeded_total_cap)``.
    """
    entries: list[tuple[FileStorage, bytes]] = []
    total_bytes = 0
    for f in files:
        chunk = _read_bounded_bytes(f, settings.max_file_size_bytes)
        total_bytes += len(chunk)
        if total_bytes > settings.max_batch_total_bytes:
            return [], True
        entries.append((f, chunk))
    return entries, False


def _make_manifest_item(
    index: int,
    input_name: str,
    source_format: str | None,
    output_file: str | None,
    status: str,
    error_code: str | None = None,
    message: str | None = None,
) -> dict[str, Any]:
    """Create a structured batch manifest entry."""
    return {
        "index": index,
        "input_name": input_name,
        "source_format": source_format,
        "output_file": output_file,
        "status": status,
        "error_code": error_code,
        "message": message,
    }


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(_err: RequestEntityTooLarge) -> tuple[Response, int]:
    """Return 413 JSON response when the request payload exceeds limits."""
    return (
        jsonify(
            {
                "error": "Upload exceeds the maximum allowed size.",
                "code": "FILE_TOO_LARGE",
            }
        ),
        413,
    )


@app.errorhandler(429)
def handle_rate_limit(err: Exception) -> tuple[Response, int]:
    """Return 429 JSON response with Retry-After when a client exceeds rate limits."""
    retry_after = extract_retry_after_seconds(err)
    resp = jsonify(
        {
            "error": "Too many requests. Please wait a moment and try again.",
            "code": "RATE_LIMITED",
        }
    )
    resp.headers["Retry-After"] = str(retry_after)
    return resp, 429


@app.route("/health", methods=["GET"])
@limiter.exempt
def health() -> Response:
    """Return service liveness status."""
    return jsonify({"status": "ok"})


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
        return jsonify({"error": "No file uploaded.", "code": "VALIDATION_ERROR"}), 400

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return (
            jsonify(
                {
                    "error": f"Unsupported target format: {target}",
                    "code": "UNSUPPORTED_FORMAT",
                }
            ),
            400,
        )

    start = time.perf_counter()
    try:
        file_bytes, source, base_name = _parse_and_validate_upload(
            request.files["file"]
        )
        data, download_name, mimetype = convert_file(
            file_bytes, source, target, base_name
        )
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info("convert %s->%s ok (%dms)", source, target, elapsed_ms)
        return build_response(data, download_name, mimetype)
    except ValidationError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except ServiceBusyError as exc:
        logger.warning("convert service_busy")
        return _busy_response(exc)
    except ConversionTimeoutError as exc:
        logger.warning("convert timeout")
        return jsonify({"error": str(exc), "code": "TIMEOUT"}), 504
    except Exception:
        logger.exception("convert failed unexpectedly")
        return (
            jsonify(
                {
                    "error": "Conversion failed due to an internal error.",
                    "code": "CONVERSION_FAILED",
                }
            ),
            500,
        )


@app.route("/convert-batch", methods=["POST"])
@limiter.limit(settings.ratelimit_batch)
def convert_batch() -> Response | tuple[Response, int]:
    """Convert multiple files into a ZIP with successful outputs and manifest.json."""
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files uploaded.", "code": "VALIDATION_ERROR"}), 400
    if len(files) > settings.max_batch_files:
        return (
            jsonify(
                {
                    "error": f"Maximum {settings.max_batch_files} files allowed per batch.",
                    "code": "VALIDATION_ERROR",
                }
            ),
            400,
        )

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return (
            jsonify(
                {
                    "error": f"Unsupported target format: {target}",
                    "code": "UNSUPPORTED_FORMAT",
                }
            ),
            400,
        )

    uploads, exceeded = _read_multi_uploads(files)
    if exceeded:
        return (
            jsonify(
                {
                    "error": (
                        "Total upload exceeds the "
                        f"{settings.max_batch_total_mb} MB batch limit."
                    ),
                    "code": "FILE_TOO_LARGE",
                }
            ),
            413,
        )

    start = time.perf_counter()
    deadline = time.monotonic() + settings.batch_budget_sec
    manifest_items: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    used_names: set[str] = {"manifest.json"}
    zip_buf = BytesIO()

    with (
        conversion_deadline(deadline),
        zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf,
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
                    file_storage, pre_read_bytes=raw_bytes
                )
                data, out_name, _ = convert_file(file_bytes, source, target, base_name)
                safe_out = sanitize_download_filename(out_name, fallback=f"file_{idx}")
                if safe_out in used_names:
                    if "." in safe_out:
                        stem, ext = safe_out.rsplit(".", 1)
                        safe_out = f"{stem}_{idx}.{ext}"
                    else:
                        safe_out = f"{safe_out}_{idx}"
                used_names.add(safe_out)
                zf.writestr(safe_out, data)
                succeeded += 1
                manifest_items.append(
                    _make_manifest_item(idx, safe_input, source, safe_out, "ok")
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
            except ServiceBusyError as exc:
                failed += 1
                manifest_items.append(
                    _make_manifest_item(
                        idx,
                        safe_input,
                        source,
                        None,
                        "error",
                        "SERVICE_BUSY",
                        str(exc),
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
                        "Conversion timed out.",
                    )
                )
            except Exception:
                failed += 1
                logger.warning("convert-batch item failed outcome=error")
                manifest_items.append(
                    _make_manifest_item(
                        idx,
                        safe_input,
                        source,
                        None,
                        "error",
                        "CONVERSION_FAILED",
                        "File conversion failed due to an internal error.",
                    )
                )

        manifest = {
            "target_format": target,
            "total": len(uploads),
            "succeeded": succeeded,
            "failed": failed,
            "items": manifest_items,
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

    elapsed_ms = int((time.perf_counter() - start) * 1000)
    logger.info(
        "convert-batch total=%d succeeded=%d failed=%d target=%s (%dms)",
        len(uploads),
        succeeded,
        failed,
        target,
        elapsed_ms,
    )
    return build_response(
        zip_buf.getvalue(), f"converted_{target}s.zip", "application/zip"
    )


@app.route("/merge", methods=["POST"])
@limiter.limit(settings.ratelimit_merge)
def merge() -> Response | tuple[Response, int]:
    """Validate and merge 2..MAX_BATCH_FILES files into a single target output."""
    files = request.files.getlist("files")
    if len(files) < 2:
        return (
            jsonify(
                {
                    "error": "Upload at least 2 files to merge.",
                    "code": "VALIDATION_ERROR",
                }
            ),
            400,
        )
    if len(files) > settings.max_batch_files:
        return (
            jsonify(
                {
                    "error": f"Maximum {settings.max_batch_files} files allowed per merge.",
                    "code": "VALIDATION_ERROR",
                }
            ),
            400,
        )

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return (
            jsonify(
                {
                    "error": f"Unsupported target format: {target}",
                    "code": "UNSUPPORTED_FORMAT",
                }
            ),
            400,
        )

    uploads, exceeded = _read_multi_uploads(files)
    if exceeded:
        return (
            jsonify(
                {
                    "error": (
                        "Total upload exceeds the "
                        f"{settings.max_batch_total_mb} MB merge limit."
                    ),
                    "code": "FILE_TOO_LARGE",
                }
            ),
            413,
        )

    start = time.perf_counter()
    deadline = time.monotonic() + settings.merge_budget_sec
    try:
        with conversion_deadline(deadline):
            validated = [
                _parse_and_validate_upload(f, pre_read_bytes=raw_bytes)
                for f, raw_bytes in uploads
            ]
            data, download_name, mimetype = merge_files(validated, target)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info(
            "merge (%d files -> %s) ok (%dms)", len(uploads), target, elapsed_ms
        )
        return build_response(data, download_name, mimetype)
    except ValidationError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except ServiceBusyError as exc:
        logger.warning("merge service_busy")
        return _busy_response(exc)
    except ConversionTimeoutError as exc:
        logger.warning("merge timeout")
        return jsonify({"error": str(exc), "code": "TIMEOUT"}), 504
    except Exception:
        logger.exception("merge failed unexpectedly")
        return (
            jsonify(
                {
                    "error": "Merge failed due to an internal error.",
                    "code": "CONVERSION_FAILED",
                }
            ),
            500,
        )


if __name__ == "__main__":
    app.run(debug=settings.flask_debug, port=settings.port)
