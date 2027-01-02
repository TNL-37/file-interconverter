"""Shared upload validation, option parsing, post-processing, and HTTP responses."""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import json
import os
from typing import Any, IO

from flask import Response, send_file
from werkzeug.datastructures import FileStorage, ImmutableMultiDict

from config import Config
from converters import (
    validate_conversion_mode,
    validate_image_quality,
    validate_max_dim,
    validate_ocr_lang,
    validate_page_range_syntax,
    validate_pdf_rotation,
)
from converters.options import validate_formula_mode, validate_sheet_name
from converters.spreadsheet import validate_csv_delimiter
from converters.pdf import rotate_pdf_pages, strip_pdf_metadata
from extensions import record_input_size, set_log_ctx
from utilities.filenames import sanitize_download_filename
from validators import ValidationError, decrypt_pdf_if_encrypted, validate_file_content


@dataclass(frozen=True)
class ConversionOptions:
    """Validated request-scoped conversion parameters."""

    mode: str = "standard"
    quality: int | None = None
    ocr_lang: str = "eng"
    max_dim: int | None = None
    strip_metadata: bool = False
    rotate: int | None = None
    custom_output: str | None = None
    page_range: str | None = None
    pdf_password: str | None = None
    ocr_preprocess: bool = False
    ocr_auto_orient: bool = False
    sheet_name: str | None = None
    csv_delimiter: str | None = None
    formula_mode: str = "values"

    def log_fields(self) -> dict[str, Any]:
        """Return privacy-safe option fields suitable for structured JSON logs."""
        return {
            "mode": self.mode,
            "quality": self.quality,
            "ocr_lang": self.ocr_lang,
            "max_dim": self.max_dim,
            "strip_metadata": self.strip_metadata,
            "rotate": self.rotate,
        }


def parse_bool_flag(raw: str | None) -> bool:
    """Parse an optional boolean form flag ('true', '1', 'yes', 'on')."""
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true", "yes", "on")


def parse_conversion_options(
    form: ImmutableMultiDict[str, str],
    *,
    allow_page_range: bool,
    record_log_ctx: bool = True,
) -> ConversionOptions:
    """Validate form parameters shared across /convert, /convert-batch, and /merge."""
    mode = validate_conversion_mode(form.get("mode"))
    quality = validate_image_quality(form.get("quality"))
    ocr_lang = validate_ocr_lang(form.get("ocr_lang"))
    max_dim = validate_max_dim(form.get("max_dim"))
    strip_metadata = parse_bool_flag(form.get("strip_metadata"))
    rotate = validate_pdf_rotation(form.get("rotate"))
    custom_output = form.get("output_name")
    raw_page_range = form.get("page_range")
    page_range: str | None = None
    if allow_page_range:
        page_range = validate_page_range_syntax(raw_page_range)
    elif (raw_page_range or "").strip():
        raise ValidationError(
            "Page range selection is only supported for single PDF conversions.",
            code="VALIDATION_ERROR",
        )
    pdf_password = form.get("password") or None
    ocr_preprocess = parse_bool_flag(form.get("ocr_preprocess"))
    ocr_auto_orient = parse_bool_flag(form.get("ocr_auto_orient"))
    sheet_name = validate_sheet_name(form.get("sheet"))
    csv_delimiter = validate_csv_delimiter(form.get("delimiter"))
    formula_mode = validate_formula_mode(form.get("formula_mode"))

    opts = ConversionOptions(
        mode=mode,
        quality=quality,
        ocr_lang=ocr_lang,
        max_dim=max_dim,
        strip_metadata=strip_metadata,
        rotate=rotate,
        custom_output=custom_output,
        page_range=page_range,
        pdf_password=pdf_password,
        ocr_preprocess=ocr_preprocess,
        ocr_auto_orient=ocr_auto_orient,
        sheet_name=sheet_name,
        csv_delimiter=csv_delimiter,
        formula_mode=formula_mode,
    )
    if record_log_ctx:
        set_log_ctx(**opts.log_fields())
    return opts


def read_bounded_bytes(file_storage: FileStorage, max_bytes: int) -> bytes:
    """Read up to max_bytes + 1 from an uploaded stream to enforce caps early."""
    return file_storage.read(max_bytes + 1)


def read_multi_uploads(
    files: list[FileStorage],
    *,
    active_settings: Config,
) -> tuple[list[tuple[FileStorage, bytes]], bool, int]:
    """Read multiple uploads while enforcing the combined byte budget."""
    entries: list[tuple[FileStorage, bytes]] = []
    total_bytes = 0
    for file_storage in files:
        chunk = read_bounded_bytes(file_storage, active_settings.max_file_size_bytes)
        total_bytes += len(chunk)
        if total_bytes > active_settings.max_batch_total_bytes:
            return [], True, total_bytes
        entries.append((file_storage, chunk))
    return entries, False, total_bytes


def parse_and_validate_upload(
    file_storage: FileStorage,
    *,
    active_settings: Config,
    pre_read_bytes: bytes | None = None,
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
        else read_bounded_bytes(file_storage, active_settings.max_file_size_bytes)
    )
    if record_size:
        record_input_size(len(file_bytes))
    source = validate_file_content(file_bytes, raw_ext, password=password)
    if source == "pdf":
        file_bytes = decrypt_pdf_if_encrypted(file_bytes, password=password)
    return file_bytes, source, base_name


def apply_pdf_postprocess(
    data: bytes,
    target: str,
    *,
    rotate: int | None,
    strip_metadata: bool,
) -> bytes:
    """Apply optional clockwise rotation and metadata stripping to PDF outputs."""
    if target != "pdf":
        return data
    output = data
    if rotate is not None:
        output = rotate_pdf_pages(output, rotate)
    if strip_metadata:
        output = strip_pdf_metadata(output)
    return output


def attach_warning_headers(
    resp: Response, warnings: list[dict[str, Any]] | None
) -> None:
    """Attach bounded JSON warning metadata headers when warnings exist."""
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


def build_download_response(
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
    attach_warning_headers(resp, warnings)
    return resp


def _stream_byte_length(stream: IO[bytes]) -> int | None:
    try:
        pos = stream.tell()
        stream.seek(0, os.SEEK_END)
        length = stream.tell()
        stream.seek(pos)
        return length if length >= 0 else None
    except Exception:
        return None


def build_stream_download_response(
    stream: IO[bytes],
    filename: str,
    mimetype: str,
    *,
    warnings: list[dict[str, Any]] | None = None,
) -> Response:
    """Stream a seekable file/SpooledTemporaryFile response and close it on exit."""
    safe_name = sanitize_download_filename(filename)
    try:
        stream.seek(0)
        content_length = _stream_byte_length(stream)
        resp = send_file(
            stream,
            mimetype=mimetype,
            as_attachment=True,
            download_name=safe_name,
        )
    except Exception:
        try:
            stream.close()
        except Exception:
            pass
        raise
    resp.call_on_close(stream.close)
    resp.headers["Content-Disposition"] = f'attachment; filename="{safe_name}"'
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    if content_length is not None:
        resp.headers["Content-Length"] = str(content_length)
    attach_warning_headers(resp, warnings)
    return resp
