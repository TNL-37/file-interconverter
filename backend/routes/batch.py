"""Batch ZIP conversion blueprint."""

from __future__ import annotations

from flask import Blueprint, Response, request
from flask_limiter import Limiter

from config import Config
from errors import error_response
from extensions import (
    get_runtime_hooks,
    record_error_code,
    record_input_size,
    set_log_ctx,
)
from services.archive import create_batch_archive_stream
from services.processing import (
    build_stream_download_response,
    parse_conversion_options,
    read_multi_uploads,
)
from utilities.filenames import apply_custom_output_name
from validators import SUPPORTED_FORMATS, ValidationError, normalize_ext


def create_batch_blueprint(limiter: Limiter, active_settings: Config) -> Blueprint:
    """Build the POST /convert-batch blueprint."""
    bp = Blueprint("batch", __name__)

    @bp.route("/convert-batch", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_batch)
    def convert_batch() -> Response | tuple[Response, int]:
        """Convert multiple files into a ZIP with successful outputs and manifest.json."""
        hooks = get_runtime_hooks()
        runtime_settings = hooks.get_settings()
        files = request.files.getlist("files")
        if not files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No files uploaded.")
        if len(files) > runtime_settings.max_batch_files:
            record_error_code("VALIDATION_ERROR")
            return error_response(
                "VALIDATION_ERROR",
                f"Maximum {runtime_settings.max_batch_files} files allowed per batch.",
            )

        target = normalize_ext(request.form.get("target_format", ""))
        if target not in SUPPORTED_FORMATS:
            record_error_code("UNSUPPORTED_FORMAT")
            return error_response("UNSUPPORTED_FORMAT", "Unsupported target format.")

        try:
            options = parse_conversion_options(request.form, allow_page_range=False)
        except ValidationError as exc:
            record_error_code(exc.code)
            return error_response(exc.code, str(exc))

        set_log_ctx(target_format=target, file_count=len(files))

        uploads, exceeded, total_bytes = read_multi_uploads(
            files, active_settings=runtime_settings
        )
        record_input_size(total_bytes)
        if exceeded:
            record_error_code("FILE_TOO_LARGE")
            return error_response(
                "FILE_TOO_LARGE",
                f"Total upload exceeds the {runtime_settings.max_batch_total_mb} MB batch limit.",
            )

        result = create_batch_archive_stream(
            uploads,
            target=target,
            options=options,
            active_settings=runtime_settings,
            convert_fn=hooks.get_convert_file(),
        )
        set_log_ctx(
            source_format=result.batch_source,
            succeeded=result.succeeded,
            failed=result.failed,
            outcome="ok" if result.failed == 0 else "partial_error",
        )
        zip_name = apply_custom_output_name(
            f"converted_{target}s.zip", options.custom_output
        )
        return build_stream_download_response(
            result.zip_spool, zip_name, "application/zip"
        )

    return bp
