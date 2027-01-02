"""Single-file conversion blueprint."""

from __future__ import annotations

from flask import Blueprint, Response, request
from flask_limiter import Limiter

from config import Config
from errors import error_response
from extensions import get_runtime_hooks, record_error_code, set_log_ctx
from services.conversion import execute_single_conversion, map_conversion_exception
from services.processing import build_download_response, parse_conversion_options
from validators import SUPPORTED_FORMATS, normalize_ext


def create_convert_blueprint(limiter: Limiter, active_settings: Config) -> Blueprint:
    """Build the POST /convert blueprint."""
    bp = Blueprint("convert", __name__)

    @bp.route("/convert", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def convert() -> Response | tuple[Response, int]:
        """Validate and convert a single uploaded file into the target format."""
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No file uploaded.")

        target = normalize_ext(request.form.get("target_format", ""))
        if target not in SUPPORTED_FORMATS:
            record_error_code("UNSUPPORTED_FORMAT")
            return error_response("UNSUPPORTED_FORMAT", "Unsupported target format.")
        set_log_ctx(target_format=target)

        hooks = get_runtime_hooks()
        try:
            options = parse_conversion_options(request.form, allow_page_range=True)
            data, download_name, mimetype, conv_warnings = execute_single_conversion(
                request.files["file"],
                target=target,
                options=options,
                active_settings=hooks.get_settings(),
                convert_fn=hooks.get_convert_file(),
            )
            return build_download_response(
                data, download_name, mimetype, warnings=conv_warnings
            )
        except Exception as exc:
            return map_conversion_exception(exc)

    return bp
