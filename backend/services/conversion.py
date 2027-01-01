"""Orchestration services for single conversion, merge, readiness, and errors."""

from __future__ import annotations

from collections.abc import Callable
import importlib.util
import shutil
import time
from typing import Any

from flask import Response
from werkzeug.datastructures import FileStorage

from config import Config
from converters import (
    ConversionTimeoutError,
    ServiceBusyError,
    conversion_deadline,
    conversion_warnings_context,
    select_pdf_pages,
)
from errors import error_response
from extensions import record_error_code, set_log_ctx
from services.processing import (
    ConversionOptions,
    apply_pdf_postprocess,
    parse_and_validate_upload,
)
from utilities.filenames import apply_custom_output_name
from validators import ValidationError


def check_readiness(active_settings: Config) -> dict[str, Any]:
    """Check enabled conversion engines without exposing system paths or versions."""
    checks: dict[str, bool] = {}
    if active_settings.feature_libreoffice:
        checks["libreoffice"] = shutil.which("soffice") is not None
    if active_settings.feature_ocr:
        checks["ocr"] = shutil.which("tesseract") is not None
    if active_settings.feature_pdf2docx:
        checks["pdf2docx"] = importlib.util.find_spec("pdf2docx") is not None
    is_ready = all(checks.values())
    return {"status": "ready" if is_ready else "degraded", "checks": checks}


def execute_single_conversion(
    file_storage: FileStorage,
    *,
    target: str,
    options: ConversionOptions,
    active_settings: Config,
    convert_fn: Callable[..., tuple[bytes, str, str]],
) -> tuple[bytes, str, str, list[dict[str, Any]]]:
    """Validate, convert, post-process, and name a single uploaded file."""
    file_bytes, source, base_name = parse_and_validate_upload(
        file_storage,
        active_settings=active_settings,
        record_size=True,
        password=options.pdf_password,
    )
    set_log_ctx(source_format=source)
    if options.page_range is not None:
        if source != "pdf":
            raise ValidationError(
                "Page range selection is only supported for PDF files.",
                code="VALIDATION_ERROR",
            )
        file_bytes = select_pdf_pages(file_bytes, options.page_range)
    with conversion_warnings_context() as conv_warnings:
        data, download_name, mimetype = convert_fn(
            file_bytes,
            source,
            target,
            base_name,
            mode=options.mode,
            quality=options.quality,
            ocr_lang=options.ocr_lang,
            max_dim=options.max_dim,
            ocr_preprocess=options.ocr_preprocess,
            ocr_auto_orient_flag=options.ocr_auto_orient,
            sheet=options.sheet_name,
            delimiter=options.csv_delimiter,
            formula_mode=options.formula_mode,
        )
    data = apply_pdf_postprocess(
        data,
        target,
        rotate=options.rotate,
        strip_metadata=options.strip_metadata,
    )
    download_name = apply_custom_output_name(download_name, options.custom_output)
    return data, download_name, mimetype, conv_warnings


def execute_merge_conversion(
    uploads: list[tuple[FileStorage, bytes]],
    *,
    target: str,
    options: ConversionOptions,
    active_settings: Config,
    merge_fn: Callable[..., tuple[bytes, str, str]],
) -> tuple[bytes, str, str, list[dict[str, Any]]]:
    """Validate and merge 2..MAX_BATCH_FILES uploads under the merge deadline."""
    deadline = time.monotonic() + active_settings.merge_budget_sec
    with conversion_deadline(deadline):
        validated = [
            parse_and_validate_upload(
                f,
                active_settings=active_settings,
                pre_read_bytes=raw_bytes,
                password=options.pdf_password,
            )
            for f, raw_bytes in uploads
        ]
        sources = {src for _, src, _ in validated}
        merge_source = next(iter(sources)) if len(sources) == 1 else "mixed"
        set_log_ctx(source_format=merge_source)
        with conversion_warnings_context() as merge_warnings:
            data, download_name, mimetype = merge_fn(
                validated,
                target,
                mode=options.mode,
                quality=options.quality,
                ocr_lang=options.ocr_lang,
                max_dim=options.max_dim,
                ocr_preprocess=options.ocr_preprocess,
                ocr_auto_orient_flag=options.ocr_auto_orient,
                sheet=options.sheet_name,
                delimiter=options.csv_delimiter,
                formula_mode=options.formula_mode,
            )
    data = apply_pdf_postprocess(
        data,
        target,
        rotate=options.rotate,
        strip_metadata=options.strip_metadata,
    )
    download_name = apply_custom_output_name(download_name, options.custom_output)
    return data, download_name, mimetype, merge_warnings


def map_conversion_exception(exc: Exception) -> tuple[Response, int]:
    """Convert domain/unexpected exceptions into safe catalog error envelopes."""
    if isinstance(exc, ValidationError):
        record_error_code(exc.code)
        return error_response(exc.code, str(exc))
    if isinstance(exc, ServiceBusyError):
        record_error_code("SERVICE_BUSY")
        return error_response("SERVICE_BUSY", retry_after=exc.retry_after)
    if isinstance(exc, ConversionTimeoutError):
        record_error_code("TIMEOUT")
        return error_response("TIMEOUT")
    set_log_ctx(error_code="CONVERSION_FAILED", error_type=type(exc).__name__)
    return error_response("CONVERSION_FAILED")
