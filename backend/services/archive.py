"""Batch manifest assembly and spooled ZIP archive generation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
import tempfile
import time
from typing import Any
import zipfile

from werkzeug.datastructures import FileStorage

from config import Config
from converters import (
    ConversionTimeoutError,
    ServiceBusyError,
    conversion_deadline,
    conversion_warnings_context,
)
from errors import resolve_error
from extensions import set_log_ctx
from services.cleanup import DEFAULT_SPOOL_MAX_BYTES, safe_close
from services.processing import (
    ConversionOptions,
    apply_pdf_postprocess,
    parse_and_validate_upload,
)
from utilities.filenames import (
    RESERVED_ZIP_NAMES,
    sanitize_download_filename,
    unique_filename,
)
from validators import ValidationError


@dataclass(frozen=True)
class BatchArchiveResult:
    """Outcome summary returned after packaging a batch conversion ZIP."""

    zip_bytes: bytes
    batch_source: str | None
    succeeded: int
    failed: int
    warning_count: int


@dataclass(frozen=True)
class BatchArchiveStreamResult:
    """Outcome summary owning an open SpooledTemporaryFile ZIP archive."""

    zip_spool: tempfile.SpooledTemporaryFile[bytes]
    batch_source: str | None
    succeeded: int
    failed: int
    warning_count: int


def make_manifest_item(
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


def build_batch_manifest(
    *,
    target: str,
    total: int,
    succeeded: int,
    failed: int,
    warning_count: int,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build the top-level JSON manifest embedded inside batch ZIP responses."""
    return {
        "target_format": target,
        "total": total,
        "succeeded": succeeded,
        "failed": failed,
        "warning_count": warning_count,
        "items": items,
    }


def create_batch_archive_stream(
    uploads: list[tuple[FileStorage, bytes]],
    *,
    target: str,
    options: ConversionOptions,
    active_settings: Config,
    convert_fn: Callable[..., tuple[bytes, str, str]],
    spool_max_bytes: int = DEFAULT_SPOOL_MAX_BYTES,
) -> BatchArchiveStreamResult:
    """Convert batch uploads into an open SpooledTemporaryFile ZIP (caller closes)."""
    deadline = time.monotonic() + active_settings.batch_budget_sec
    manifest_items: list[dict[str, Any]] = []
    seen_sources: set[str] = set()
    succeeded = 0
    failed = 0
    warning_count = 0
    used_names: set[str] = {name.casefold() for name in RESERVED_ZIP_NAMES}

    zip_spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
        max_size=spool_max_bytes
    )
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
                        make_manifest_item(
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
                    file_bytes, source, base_name = parse_and_validate_upload(
                        file_storage,
                        active_settings=active_settings,
                        pre_read_bytes=raw_bytes,
                        password=options.pdf_password,
                    )
                    seen_sources.add(source)
                    with conversion_warnings_context() as item_warnings:
                        data, out_name, _ = convert_fn(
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
                        make_manifest_item(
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
                        make_manifest_item(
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
                        make_manifest_item(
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
                        make_manifest_item(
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
                    set_log_ctx(error_type=type(exc).__name__)
                    manifest_items.append(
                        make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            None,
                            "error",
                            "CONVERSION_FAILED",
                        )
                    )

            manifest = build_batch_manifest(
                target=target,
                total=len(uploads),
                succeeded=succeeded,
                failed=failed,
                warning_count=warning_count,
                items=manifest_items,
            )
            zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

        zip_spool.seek(0)
    except Exception:
        safe_close(zip_spool)
        raise

    batch_source = (
        next(iter(seen_sources))
        if len(seen_sources) == 1
        else ("mixed" if seen_sources else None)
    )
    return BatchArchiveStreamResult(
        zip_spool=zip_spool,
        batch_source=batch_source,
        succeeded=succeeded,
        failed=failed,
        warning_count=warning_count,
    )


def create_batch_archive(
    uploads: list[tuple[FileStorage, bytes]],
    *,
    target: str,
    options: ConversionOptions,
    active_settings: Config,
    convert_fn: Callable[..., tuple[bytes, str, str]],
) -> BatchArchiveResult:
    """Convert batch uploads into in-memory ZIP bytes (compatibility wrapper)."""
    streamed = create_batch_archive_stream(
        uploads,
        target=target,
        options=options,
        active_settings=active_settings,
        convert_fn=convert_fn,
    )
    try:
        zip_bytes = streamed.zip_spool.read()
    finally:
        safe_close(streamed.zip_spool)
    return BatchArchiveResult(
        zip_bytes=zip_bytes,
        batch_source=streamed.batch_source,
        succeeded=streamed.succeeded,
        failed=streamed.failed,
        warning_count=streamed.warning_count,
    )
