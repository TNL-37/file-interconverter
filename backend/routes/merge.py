"""Cross-format file merge blueprint."""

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
from services.conversion import execute_merge_conversion, map_conversion_exception
from services.processing import (
    build_download_response,
    parse_conversion_options,
    read_multi_uploads,
)
from validators import SUPPORTED_FORMATS, ValidationError, normalize_ext


def create_merge_blueprint(limiter: Limiter, active_settings: Config) -> Blueprint:
    """Build the POST /merge blueprint."""
    bp = Blueprint("merge", __name__)

    @bp.route("/merge", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_merge)
    def merge() -> Response | tuple[Response, int]:
        """Validate and merge 2..MAX_BATCH_FILES files into a single target output."""
        hooks = get_runtime_hooks()
        runtime_settings = hooks.get_settings()
        files = request.files.getlist("files")
        if len(files) < 2:
            record_error_code("VALIDATION_ERROR")
            return error_response(
                "VALIDATION_ERROR", "Upload at least 2 files to merge."
            )
        if len(files) > runtime_settings.max_batch_files:
            record_error_code("VALIDATION_ERROR")
            return error_response(
                "VALIDATION_ERROR",
                f"Maximum {runtime_settings.max_batch_files} files allowed per merge.",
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
                f"Total upload exceeds the {runtime_settings.max_batch_total_mb} MB merge limit.",
            )

        try:
            data, download_name, mimetype, merge_warnings = execute_merge_conversion(
                uploads,
                target=target,
                options=options,
                active_settings=runtime_settings,
                merge_fn=hooks.get_merge_files(),
            )
            return build_download_response(
                data, download_name, mimetype, warnings=merge_warnings
            )
        except Exception as exc:
            return map_conversion_exception(exc)

    return bp
