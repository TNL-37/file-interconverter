"""Bounded job execution, transient retries, cancellation checks, and RQ entry."""

from __future__ import annotations

from collections.abc import Callable
import json
import logging
import time
from typing import Any
import zipfile

from config import Config, settings as default_settings
from converters import (
    ConversionTimeoutError,
    ServiceBusyError,
    conversion_deadline,
    conversion_warnings_context,
    convert_file as default_convert_file,
    select_pdf_pages,
)
from errors import resolve_error
from jobs.models import (
    JobRecord,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PROCESSING,
)
from jobs.store import JobStore
from services.archive import build_batch_manifest, make_manifest_item
from services.cleanup import managed_spooled_file
from services.processing import ConversionOptions, apply_pdf_postprocess
from utilities.filenames import (
    RESERVED_ZIP_NAMES,
    apply_custom_output_name,
    sanitize_download_filename,
    unique_filename,
)
from validators import ValidationError

logger = logging.getLogger("file-interconverter")


def _is_cancelled(store: JobStore, job_id: str) -> bool:
    latest = store.get(job_id)
    return latest is not None and (
        latest.cancel_requested or latest.status == STATUS_CANCELLED
    )


def _update_stage(
    store: JobStore,
    job_id: str,
    *,
    stage: str,
    ttl_sec: int,
    status: str = STATUS_PROCESSING,
) -> JobRecord | None:
    rec = store.get(job_id)
    if rec is None:
        return None
    if rec.cancel_requested or rec.status == STATUS_CANCELLED:
        return rec
    rec.status = status
    rec.stage = stage
    if rec.started_at is None:
        rec.started_at = time.time()
    store.save(rec, ttl_sec)
    return rec


def _mark_cancelled(store: JobStore, job_id: str, ttl_sec: int) -> None:
    store.delete_artifact(job_id)
    rec = store.get(job_id)
    if rec is None:
        return
    rec.status = STATUS_CANCELLED
    rec.stage = "cancelled"
    rec.finished_at = time.time()
    store.save(rec, ttl_sec)


def _mark_failed(
    store: JobStore,
    job_id: str,
    code: str,
    message: str | None,
    ttl_sec: int,
    *,
    error_type: str | None = None,
) -> None:
    store.delete_artifact(job_id)
    safe_code, _, safe_msg = resolve_error(code, message)
    rec = store.get(job_id)
    if rec is None:
        return
    rec.status = STATUS_FAILED
    rec.stage = "failed"
    rec.error_code = safe_code
    rec.error_message = safe_msg
    rec.finished_at = time.time()
    store.save(rec, ttl_sec)
    logger.warning(
        "async_job_failed",
        extra={
            "event": {
                "error_code": safe_code,
                "error_type": error_type or safe_code,
                "outcome": "error",
            }
        },
    )


def _run_single_payload(
    file_bytes: bytes,
    source: str,
    base_name: str,
    target: str,
    options: ConversionOptions,
    convert_fn: Callable[..., tuple[bytes, str, str]],
) -> tuple[bytes, str, str, list[dict[str, Any]]]:
    data_in = file_bytes
    if options.page_range is not None:
        if source != "pdf":
            raise ValidationError(
                "Page range selection is only supported for PDF files.",
                code="VALIDATION_ERROR",
            )
        data_in = select_pdf_pages(data_in, options.page_range)
    with conversion_warnings_context() as conv_warnings:
        out_bytes, out_name, mimetype = convert_fn(
            data_in,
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
    out_bytes = apply_pdf_postprocess(
        out_bytes,
        target,
        rotate=options.rotate,
        strip_metadata=options.strip_metadata,
    )
    out_name = apply_custom_output_name(out_name, options.custom_output)
    return out_bytes, out_name, mimetype, conv_warnings


def _run_batch_payload(
    items: list[tuple[bytes, str, str, str]],
    target: str,
    options: ConversionOptions,
    active_settings: Config,
    convert_fn: Callable[..., tuple[bytes, str, str]],
    cancel_check: Callable[[], bool],
) -> tuple[bytes, str, str, list[dict[str, Any]]]:
    deadline = time.monotonic() + active_settings.batch_budget_sec
    manifest_items: list[dict[str, Any]] = []
    succeeded = 0
    failed = 0
    warning_count = 0
    used_names: set[str] = {n.casefold() for n in RESERVED_ZIP_NAMES}
    collected_warnings: list[dict[str, Any]] = []

    with managed_spooled_file() as zip_spool:
        with (
            conversion_deadline(deadline),
            zipfile.ZipFile(zip_spool, "w", zipfile.ZIP_DEFLATED) as zf,
        ):
            for idx, (file_bytes, source, base_name, orig_name) in enumerate(items, 1):
                if cancel_check():
                    raise InterruptedError("cancelled")
                safe_input = sanitize_download_filename(
                    orig_name, fallback=f"file_{idx}"
                )
                if time.monotonic() >= deadline:
                    failed += 1
                    manifest_items.append(
                        make_manifest_item(
                            idx,
                            safe_input,
                            source,
                            None,
                            "error",
                            "TIMEOUT",
                            "Batch time budget exceeded.",
                        )
                    )
                    continue
                try:
                    with conversion_warnings_context() as item_warnings:
                        out_bytes, out_name, _ = convert_fn(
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
                    out_bytes = apply_pdf_postprocess(
                        out_bytes,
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
                    zf.writestr(safe_out, out_bytes)
                    succeeded += 1
                    warning_count += len(item_warnings)
                    collected_warnings.extend(item_warnings)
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
                            idx, safe_input, source, None, "error", exc.code, str(exc)
                        )
                    )
                except ServiceBusyError:
                    failed += 1
                    manifest_items.append(
                        make_manifest_item(
                            idx, safe_input, source, None, "error", "SERVICE_BUSY"
                        )
                    )
                except ConversionTimeoutError:
                    failed += 1
                    manifest_items.append(
                        make_manifest_item(
                            idx, safe_input, source, None, "error", "TIMEOUT"
                        )
                    )
                except Exception:
                    failed += 1
                    manifest_items.append(
                        make_manifest_item(
                            idx, safe_input, source, None, "error", "CONVERSION_FAILED"
                        )
                    )

            manifest = build_batch_manifest(
                target=target,
                total=len(items),
                succeeded=succeeded,
                failed=failed,
                warning_count=warning_count,
                items=manifest_items,
            )
            zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

        zip_spool.seek(0)
        zip_bytes = zip_spool.read()

    zip_name = apply_custom_output_name(
        f"converted_{target}s.zip", options.custom_output
    )
    return zip_bytes, zip_name, "application/zip", collected_warnings


def execute_job(
    store: JobStore,
    job_id: str,
    *,
    items: list[tuple[bytes, str, str, str]],
    target: str,
    options: ConversionOptions,
    active_settings: Config,
    convert_fn: Callable[..., tuple[bytes, str, str]] = default_convert_file,
    retry_delay_sec: float = 0.05,
) -> None:
    """Run an async conversion job with retries on ServiceBusyError and cleanup."""
    ttl = active_settings.queue_job_ttl_sec
    rec = store.get(job_id)
    if rec is None:
        return
    if rec.cancel_requested or rec.status == STATUS_CANCELLED:
        _mark_cancelled(store, job_id, ttl)
        return

    max_attempts = max(1, rec.max_retries + 1)
    deadline = time.monotonic() + active_settings.batch_budget_sec

    for attempt in range(1, max_attempts + 1):
        if _is_cancelled(store, job_id):
            _mark_cancelled(store, job_id, ttl)
            return
        cur = store.get(job_id)
        if cur is None:
            return
        cur.attempts = attempt
        cur.status = STATUS_PROCESSING
        cur.stage = "converting"
        if cur.started_at is None:
            cur.started_at = time.time()
        store.save(cur, ttl)

        try:
            with conversion_deadline(deadline):
                if rec.kind == "batch":
                    out_bytes, out_name, mime, warns = _run_batch_payload(
                        items,
                        target,
                        options,
                        active_settings,
                        convert_fn,
                        cancel_check=lambda: _is_cancelled(store, job_id),
                    )
                else:
                    file_bytes, source, base_name, _ = items[0]
                    out_bytes, out_name, mime, warns = _run_single_payload(
                        file_bytes, source, base_name, target, options, convert_fn
                    )

            if _is_cancelled(store, job_id):
                _mark_cancelled(store, job_id, ttl)
                return

            _update_stage(store, job_id, stage="packaging", ttl_sec=ttl)
            store.store_artifact(job_id, out_bytes, ttl)

            done_rec = store.get(job_id)
            if done_rec is None or done_rec.cancel_requested:
                _mark_cancelled(store, job_id, ttl)
                return

            done_rec.status = STATUS_COMPLETED
            done_rec.stage = "done"
            done_rec.finished_at = time.time()
            done_rec.expires_at = done_rec.finished_at + ttl
            done_rec.output_filename = out_name
            done_rec.output_mimetype = mime
            done_rec.output_size = len(out_bytes)
            done_rec.warnings = warns
            done_rec.error_code = None
            done_rec.error_message = None
            store.save(done_rec, ttl)
            return
        except InterruptedError:
            _mark_cancelled(store, job_id, ttl)
            return
        except ServiceBusyError as exc:
            if attempt < max_attempts and not _is_cancelled(store, job_id):
                time.sleep(min(retry_delay_sec * attempt, 2.0))
                continue
            _mark_failed(
                store,
                job_id,
                "SERVICE_BUSY",
                str(exc),
                ttl,
                error_type="ServiceBusyError",
            )
            return
        except ValidationError as exc:
            _mark_failed(
                store,
                job_id,
                exc.code,
                str(exc),
                ttl,
                error_type="ValidationError",
            )
            return
        except ConversionTimeoutError:
            _mark_failed(
                store,
                job_id,
                "TIMEOUT",
                None,
                ttl,
                error_type="ConversionTimeoutError",
            )
            return
        except Exception as exc:
            _mark_failed(
                store,
                job_id,
                "CONVERSION_FAILED",
                None,
                ttl,
                error_type=type(exc).__name__,
            )
            return


def execute_redis_job(
    job_id: str,
    redis_url: str,
    items: list[tuple[bytes, str, str, str]],
    target: str,
    options_dict: dict[str, Any],
) -> None:
    """RQ worker entrypoint reading job state from Redis."""
    import redis

    from jobs.store import RedisJobStore

    client = redis.from_url(redis_url)
    store = RedisJobStore(client)
    opts = ConversionOptions(**options_dict)
    execute_job(
        store,
        job_id,
        items=items,
        target=target,
        options=opts,
        active_settings=default_settings,
    )


def _run_rq_worker() -> None:
    import redis
    from rq import Queue, Worker

    if not default_settings.redis_url:
        raise RuntimeError("REDIS_URL must be configured to start the RQ worker.")
    conn = redis.from_url(default_settings.redis_url)
    worker = Worker(
        [Queue(default_settings.queue_name, connection=conn)], connection=conn
    )
    worker.work()


if __name__ == "__main__":  # pragma: no cover
    _run_rq_worker()
