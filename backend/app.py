from io import BytesIO
import logging
import os
import time
import zipfile

from flask import Flask, jsonify, request, send_file
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.exceptions import RequestEntityTooLarge

from converters import ConversionTimeoutError, convert_file, merge_files
from validators import (
    MAX_BATCH_FILES,
    MAX_FILE_SIZE_BYTES,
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
# Allow up to MAX_BATCH_FILES * 15 MB + multipart overhead
app.config["MAX_CONTENT_LENGTH"] = MAX_BATCH_FILES * MAX_FILE_SIZE_BYTES + (5 * 1024 * 1024)

default_origins = (
    "https://file-interconverter.vercel.app,"
    "http://localhost:5173,"
    "http://localhost:3000,"
    "http://127.0.0.1:5500"
)
allowed_origins = [
    o.strip()
    for o in os.environ.get("ALLOWED_ORIGINS", default_origins).split(",")
    if o.strip()
]
CORS(app, origins=allowed_origins)

limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["120 per hour"],
    storage_uri="memory://",
)


def _send_bytes(data: bytes, filename: str, mimetype: str):
    return send_file(
        BytesIO(data),
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
    )


def _parse_and_validate_upload(file_storage) -> tuple[bytes, str, str]:
    if not file_storage.filename or "." not in file_storage.filename:
        raise ValidationError("Invalid filename.")
    base_name, raw_ext = file_storage.filename.rsplit(".", 1)
    file_bytes = file_storage.read()
    source = validate_file_content(file_bytes, raw_ext)
    return file_bytes, source, base_name


@app.errorhandler(RequestEntityTooLarge)
def handle_large_upload(_err):
    return jsonify({"error": "Upload exceeds the maximum allowed size."}), 413


@app.errorhandler(429)
def handle_rate_limit(_err):
    return jsonify({"error": "Too many requests. Please wait a moment and try again."}), 429


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})


@app.route("/convert", methods=["POST"])
@limiter.limit("20 per minute")
def convert():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded."}), 400

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return jsonify({"error": f"Unsupported target format: {target}"}), 400

    start = time.perf_counter()
    try:
        file_bytes, source, base_name = _parse_and_validate_upload(request.files["file"])
        data, download_name, mimetype = convert_file(file_bytes, source, target, base_name)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info("convert %s->%s ok (%dms)", source, target, elapsed_ms)
        return _send_bytes(data, download_name, mimetype)
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except ConversionTimeoutError as exc:
        logger.warning("convert timeout: %s", exc)
        return jsonify({"error": str(exc)}), 504
    except Exception:
        logger.exception("convert failed unexpectedly")
        return jsonify({"error": "Conversion failed due to an internal error."}), 500


@app.route("/convert-batch", methods=["POST"])
@limiter.limit("10 per minute")
def convert_batch():
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "No files uploaded."}), 400
    if len(files) > MAX_BATCH_FILES:
        return jsonify({"error": f"Maximum {MAX_BATCH_FILES} files allowed per batch."}), 400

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
                if out_name in used_names:
                    stem, ext = out_name.rsplit(".", 1)
                    out_name = f"{stem}_{idx}.{ext}"
                used_names.add(out_name)
                zf.writestr(out_name, data)

        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info("convert-batch (%d files -> %s) ok (%dms)", len(files), target, elapsed_ms)
        return _send_bytes(zip_buf.getvalue(), f"converted_{target}s.zip", "application/zip")
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except ConversionTimeoutError as exc:
        logger.warning("convert-batch timeout: %s", exc)
        return jsonify({"error": str(exc)}), 504
    except Exception:
        logger.exception("convert-batch failed unexpectedly")
        return jsonify({"error": "Batch conversion failed due to an internal error."}), 500


@app.route("/merge", methods=["POST"])
@limiter.limit("10 per minute")
def merge():
    files = request.files.getlist("files")
    if len(files) < 2:
        return jsonify({"error": "Upload at least 2 files to merge."}), 400
    if len(files) > MAX_BATCH_FILES:
        return jsonify({"error": f"Maximum {MAX_BATCH_FILES} files allowed per merge."}), 400

    target = normalize_ext(request.form.get("target_format", ""))
    if target not in SUPPORTED_FORMATS:
        return jsonify({"error": f"Unsupported target format: {target}"}), 400

    start = time.perf_counter()
    try:
        validated = [_parse_and_validate_upload(f) for f in files]
        data, download_name, mimetype = merge_files(validated, target)
        elapsed_ms = int((time.perf_counter() - start) * 1000)
        logger.info("merge (%d files -> %s) ok (%dms)", len(files), target, elapsed_ms)
        return _send_bytes(data, download_name, mimetype)
    except ValidationError as exc:
        return jsonify({"error": str(exc)}), 400
    except ConversionTimeoutError as exc:
        logger.warning("merge timeout: %s", exc)
        return jsonify({"error": str(exc)}), 504
    except Exception:
        logger.exception("merge failed unexpectedly")
        return jsonify({"error": "Merge failed due to an internal error."}), 500


if __name__ == "__main__":
    debug_mode = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
    app.run(debug=debug_mode, port=int(os.environ.get("PORT", "5000")))