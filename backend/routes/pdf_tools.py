"""PDF compression, splitting, preview inspection, page organizer, and XLSX sheet list."""

from __future__ import annotations

from io import BytesIO
import json

from flask import Blueprint, Response, jsonify, request
from flask_limiter import Limiter
import openpyxl

from config import Config
from converters import (
    conversion_warnings_context,
    validate_image_quality,
    validate_page_range_syntax,
)
from converters.options import validate_compress_level
from converters.pdf import compress_pdf, inspect_pdf_pages, organize_pdf, split_pdf
from errors import error_response
from extensions import get_runtime_hooks, record_error_code, set_log_ctx
from services.conversion import map_conversion_exception
from services.processing import (
    build_download_response,
    parse_and_validate_upload,
    parse_bool_flag,
)
from utilities.filenames import apply_custom_output_name
from validators import ValidationError


def create_pdf_tools_blueprint(limiter: Limiter, active_settings: Config) -> Blueprint:
    """Build blueprint for PDF compression, split, preview, organize, and XLSX sheets."""
    bp = Blueprint("pdf_tools", __name__)

    @bp.route("/pdf/compress", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def pdf_compress() -> Response | tuple[Response, int]:
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No file uploaded.")
        set_log_ctx(source_format="pdf", target_format="pdf")
        hooks = get_runtime_hooks()
        try:
            level = validate_compress_level(request.form.get("level"))
            quality = validate_image_quality(request.form.get("quality"))
            pdf_password = request.form.get("password") or None
            custom_output = request.form.get("output_name")
            file_bytes, source, base_name = parse_and_validate_upload(
                request.files["file"],
                active_settings=hooks.get_settings(),
                record_size=True,
                password=pdf_password,
            )
            if source != "pdf":
                raise ValidationError(
                    "PDF compression only accepts PDF files.",
                    code="UNSUPPORTED_FORMAT",
                )
            with conversion_warnings_context() as conv_warnings:
                compressed, stats = compress_pdf(
                    file_bytes, level=level, image_quality=quality
                )
            download_name = apply_custom_output_name(
                f"{base_name}_compressed.pdf", custom_output
            )
            resp = build_download_response(
                compressed,
                download_name,
                "application/pdf",
                warnings=conv_warnings,
            )
            resp.headers["X-Original-Size"] = str(stats["original_size"])
            resp.headers["X-Compressed-Size"] = str(stats["compressed_size"])
            resp.headers["X-Size-Reduction-Pct"] = str(stats["reduction_pct"])
            return resp
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/pdf/split", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def pdf_split() -> Response | tuple[Response, int]:
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No file uploaded.")
        set_log_ctx(source_format="pdf", target_format="pdf")
        hooks = get_runtime_hooks()
        try:
            split_mode = (request.form.get("split_mode") or "each").strip().lower()
            raw_ranges = request.form.get("page_range")
            if split_mode == "range" and raw_ranges:
                for grp in (g.strip() for g in raw_ranges.split(";") if g.strip()):
                    validate_page_range_syntax(grp)
            raw_every = (request.form.get("split_every") or "").strip()
            split_every = int(raw_every) if raw_every.isdigit() else None
            if raw_every and not raw_every.isdigit():
                raise ValidationError(
                    "split_every must be a positive integer.",
                    code="VALIDATION_ERROR",
                )
            pdf_password = request.form.get("password") or None
            custom_output = request.form.get("output_name")
            file_bytes, source, base_name = parse_and_validate_upload(
                request.files["file"],
                active_settings=hooks.get_settings(),
                record_size=True,
                password=pdf_password,
            )
            if source != "pdf":
                raise ValidationError(
                    "PDF splitting only accepts PDF files.",
                    code="UNSUPPORTED_FORMAT",
                )
            zip_bytes, _ = split_pdf(
                file_bytes,
                base_name,
                mode=split_mode,
                page_range=raw_ranges,
                split_every=split_every,
            )
            zip_name = apply_custom_output_name(f"{base_name}_split.zip", custom_output)
            return build_download_response(zip_bytes, zip_name, "application/zip")
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/pdf/info", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def pdf_info() -> Response | tuple[Response, int]:
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No file uploaded.")
        set_log_ctx(source_format="pdf")
        hooks = get_runtime_hooks()
        try:
            pdf_password = request.form.get("password") or None
            raw_thumbs = request.form.get("thumbnails")
            include_thumbs = True if raw_thumbs is None else parse_bool_flag(raw_thumbs)
            file_bytes, source, _ = parse_and_validate_upload(
                request.files["file"],
                active_settings=hooks.get_settings(),
                record_size=True,
                password=pdf_password,
            )
            if source != "pdf":
                raise ValidationError(
                    "PDF info only accepts PDF files.",
                    code="UNSUPPORTED_FORMAT",
                )
            payload = inspect_pdf_pages(file_bytes, include_thumbnails=include_thumbs)
            return jsonify(payload)
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/pdf/organize", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def pdf_organize() -> Response | tuple[Response, int]:
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No file uploaded.")
        set_log_ctx(source_format="pdf", target_format="pdf")
        hooks = get_runtime_hooks()
        try:
            raw_ops = request.form.get("operations") or ""
            try:
                operations = json.loads(raw_ops)
            except (TypeError, ValueError) as exc:
                raise ValidationError(
                    "Invalid JSON in 'operations' field.",
                    code="VALIDATION_ERROR",
                ) from exc
            pdf_password = request.form.get("password") or None
            custom_output = request.form.get("output_name")
            file_bytes, source, base_name = parse_and_validate_upload(
                request.files["file"],
                active_settings=hooks.get_settings(),
                record_size=True,
                password=pdf_password,
            )
            if source != "pdf":
                raise ValidationError(
                    "PDF organize only accepts PDF files.",
                    code="UNSUPPORTED_FORMAT",
                )
            organized = organize_pdf(file_bytes, operations)
            download_name = apply_custom_output_name(
                f"{base_name}_organized.pdf", custom_output
            )
            return build_download_response(organized, download_name, "application/pdf")
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/spreadsheet/sheets", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_formats)
    def spreadsheet_sheets() -> Response | tuple[Response, int]:
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return error_response("VALIDATION_ERROR", "No file uploaded.")
        set_log_ctx(source_format="xlsx")
        hooks = get_runtime_hooks()
        try:
            active = hooks.get_settings()
            file_bytes, source, _ = parse_and_validate_upload(
                request.files["file"],
                active_settings=active,
                record_size=True,
            )
            if source != "xlsx":
                raise ValidationError(
                    "Worksheet listing only accepts XLSX files.",
                    code="UNSUPPORTED_FORMAT",
                )
            wb = openpyxl.load_workbook(BytesIO(file_bytes), read_only=True)
            try:
                names = list(wb.sheetnames)
                if len(names) > active.max_spreadsheet_sheets:
                    raise ValidationError(
                        f"Workbook exceeds the {active.max_spreadsheet_sheets}-sheet limit.",
                        code="VALIDATION_ERROR",
                    )
            finally:
                wb.close()
            return jsonify({"sheets": names})
        except Exception as exc:
            return map_conversion_exception(exc)

    return bp
