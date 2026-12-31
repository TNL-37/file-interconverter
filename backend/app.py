"""Flask REST API entrypoint for stateless file conversions."""

from __future__ import annotations

from io import BytesIO
import logging
import re
import time
import zipfile

from flask import Flask, Response, jsonify, request, send_file
from flask_cors import CORS
from flask_limiter import Limiter
from werkzeug.datastructures import FileStorage
from werkzeug.exceptions import RequestEntityTooLarge

from config import settings
from rate_limit import (
    configure_proxy_fix,
    extract_retry_after_seconds,
    get_client_ip_from_request,
    warn_if_memory_storage,
)
from converters import (
    ConversionTimeoutError,
    convert_file,
    get_formats_payload,
    merge_files,
)
from validators import (
    MAX_BATCH_FILES,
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
    headers_enabled=True,
)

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


def _parse_and_validate_upload(file_storage: FileStorage) -> tuple[bytes, str, str]:
    """Read and validate an uploaded FileStorage object."""
    if not file_storage.filename or "." not in file_storage.filename:
        raise ValidationError("Invalid filename.")
    base_name, raw_ext = file_storage.filename.rsplit(".", 1)
    file_bytes = file_storage.read()
    source = validate_file_content(file_bytes, raw_ext)
    return file_bytes, source, base_name


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(_err: RequestEntityTooLarge) -> tuple[Response, int]:
    """Return 413 JSON response when the request payload exceeds limits."""
    return jsonify({"error": "Upload exceeds the maximum allowed size."}), 413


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
        return jsonify({"error": "No file uploaded."}), 400

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return jsonify({"error": f"Unsupported target format: {target}"}), 400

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
    except ConversionTimeoutError as exc:
        logger.warning("convert timeout: %s", exc)
        return jsonify({"error": str(exc)}), 504
    except Exception:
        logger.exception("convert failed unexpectedly")
        return jsonify({"error": "Conversion failed due to an internal error."}), 500


@app.route("/convert-batch", methods=["POST"])
@limiter.limit(settings.ratelimit_batch)
def convert_batch() -> Response | tuple[Response, int]:
    """Validate and convert multiple files into a single ZIP archive."""
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files uploaded."}), 400
    if len(files) > MAX_BATCH_FILES:
        return (
            jsonify({"error": f"Maximum {MAX_BATCH_FILES} files allowed per batch."}),
            400,
        )

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return jsonify({"error": f"Unsupported target format: {target}"}), 400

    start = time.perf_counter()
    try:
        zip_buf = BytesIO()
        used_names: set[str] = set()
        with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, f in enumerate(files, 1):
                file_bytes, source, base_name = _parse_and_validate_upload(f)
                data, out_name, _ = convert_file(file_bytes, source, target, base_name)
                safe_out = sanitize_download_filename(out_name, fallback=f"file_{idx}")
                if safe_out in used_names:
                    stem, ext = safe_out.rsplit(".", 1)
                    safe_out = f"{stem}_{idx}.{ext}"
                used_names.add(safe_out)
                zf.writestr(safe_out, data)

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info(
            "convert-batch (%d files -> %s) ok (%dms)", len(files), target, elapsed_ms
        )
        return build_response(
            zip_buf.getvalue(), f"converted_{target}s.zip", "application/zip"
        )
    except ValidationError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except ConversionTimeoutError as exc:
        logger.warning("convert-batch timeout: %s", exc)
        return jsonify({"error": str(exc)}), 504
    except Exception:
        logger.exception("convert-batch failed unexpectedly")
        return (
            jsonify({"error": "Batch conversion failed due to an internal error."}),
            500,
        )


@app.route("/merge", methods=["POST"])
@limiter.limit(settings.ratelimit_merge)
def merge() -> Response | tuple[Response, int]:
    """Validate and merge 2..MAX_BATCH_FILES files into a single target output."""
    files = request.files.getlist("files")
    if len(files) < 2:
        return jsonify({"error": "Upload at least 2 files to merge."}), 400
    if len(files) > MAX_BATCH_FILES:
        return (
            jsonify({"error": f"Maximum {MAX_BATCH_FILES} files allowed per merge."}),
            400,
        )

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return jsonify({"error": f"Unsupported target format: {target}"}), 400

    start = time.perf_counter()
    try:
        validated = [_parse_and_validate_upload(f) for f in files]
        data, download_name, mimetype = merge_files(validated, target)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info("merge (%d files -> %s) ok (%dms)", len(files), target, elapsed_ms)
        return build_response(data, download_name, mimetype)
    except ValidationError as exc:
        return jsonify({"error": str(exc), "code": exc.code}), 400
    except ConversionTimeoutError as exc:
        logger.warning("merge timeout: %s", exc)
        return jsonify({"error": str(exc)}), 504
    except Exception:
        logger.exception("merge failed unexpectedly")
        return jsonify({"error": "Merge failed due to an internal error."}), 500


if __name__ == "__main__":
    app.run(debug=settings.flask_debug, port=settings.port)
