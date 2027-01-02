"""Optional asynchronous conversion job endpoints (/jobs/*)."""

from __future__ import annotations

from flask import Blueprint, Response, current_app, jsonify, request
from flask_limiter import Limiter

from config import Config
from errors import error_response
from extensions import (
    get_runtime_hooks,
    record_error_code,
    record_input_size,
    set_log_ctx,
)
from jobs.models import JOB_ID_RE
from jobs.service import JobQueueService
from services.conversion import map_conversion_exception
from services.processing import (
    build_download_response,
    parse_and_validate_upload,
    parse_conversion_options,
    read_multi_uploads,
)
from validators import SUPPORTED_FORMATS, ValidationError, normalize_ext

JOB_TOKEN_HEADER = "X-Job-Token"


def _get_job_service() -> JobQueueService | None:
    svc = current_app.extensions.get("fi_job_service")
    if isinstance(svc, JobQueueService):
        return svc
    return None


def _require_job_service() -> JobQueueService:
    svc = _get_job_service()
    if svc is None or not svc.enabled:
        raise ValidationError(
            "Asynchronous processing is not enabled on this server.",
            code="QUEUE_DISABLED",
        )
    return svc


def _extract_owner_token() -> str | None:
    token = request.headers.get(JOB_TOKEN_HEADER)
    return token.strip() if token and token.strip() else None


def create_jobs_blueprint(limiter: Limiter, active_settings: Config) -> Blueprint:
    """Build blueprint exposing optional background conversion job endpoints."""
    bp = Blueprint("jobs", __name__)

    @bp.route("/jobs/metrics", methods=["GET"])
    @limiter.limit(active_settings.ratelimit_formats)
    def jobs_metrics() -> Response:
        svc = _get_job_service()
        if svc is None:
            return jsonify({"mode": "off", "enabled": False, "counts": {}})
        return jsonify(svc.metrics())

    @bp.route("/jobs/convert", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def enqueue_convert() -> Response | tuple[Response, int]:
        try:
            svc = _require_job_service()
            if "file" not in request.files:
                raise ValidationError("No file uploaded.", code="VALIDATION_ERROR")
            target = normalize_ext(request.form.get("target_format", ""))
            if target not in SUPPORTED_FORMATS:
                raise ValidationError(
                    "Unsupported target format.", code="UNSUPPORTED_FORMAT"
                )
            set_log_ctx(target_format=target)
            options = parse_conversion_options(request.form, allow_page_range=True)
            runtime_settings = get_runtime_hooks().get_settings()
            file_bytes, source, base_name = parse_and_validate_upload(
                request.files["file"],
                active_settings=runtime_settings,
                record_size=True,
                password=options.pdf_password,
            )
            set_log_ctx(source_format=source)
            orig_name = request.files["file"].filename or f"{base_name}.{source}"
            rec, owner_token, dedup = svc.enqueue(
                kind="single",
                items=[(file_bytes, source, base_name, orig_name)],
                target=target,
                options=options,
                idempotency_key=request.headers.get("Idempotency-Key"),
            )
            status_code = 200 if dedup else 202
            resp = jsonify(rec.to_public_dict(include_token=owner_token))
            if owner_token is not None:
                resp.headers[JOB_TOKEN_HEADER] = owner_token
            return resp, status_code
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/jobs/batch", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_batch)
    def enqueue_batch() -> Response | tuple[Response, int]:
        try:
            svc = _require_job_service()
            runtime_settings = get_runtime_hooks().get_settings()
            files = request.files.getlist("files")
            if not files:
                raise ValidationError("No files uploaded.", code="VALIDATION_ERROR")
            if len(files) > runtime_settings.max_batch_files:
                raise ValidationError(
                    f"Maximum {runtime_settings.max_batch_files} files allowed per batch.",
                    code="VALIDATION_ERROR",
                )
            target = normalize_ext(request.form.get("target_format", ""))
            if target not in SUPPORTED_FORMATS:
                raise ValidationError(
                    "Unsupported target format.", code="UNSUPPORTED_FORMAT"
                )
            options = parse_conversion_options(request.form, allow_page_range=False)
            set_log_ctx(target_format=target, file_count=len(files))

            uploads, exceeded, total_bytes = read_multi_uploads(
                files, active_settings=runtime_settings
            )
            record_input_size(total_bytes)
            if exceeded:
                raise ValidationError(
                    f"Total upload exceeds the {runtime_settings.max_batch_total_mb} MB batch limit.",
                    code="FILE_TOO_LARGE",
                )

            items: list[tuple[bytes, str, str, str]] = []
            for f_storage, raw_bytes in uploads:
                file_bytes, source, base_name = parse_and_validate_upload(
                    f_storage,
                    active_settings=runtime_settings,
                    pre_read_bytes=raw_bytes,
                    password=options.pdf_password,
                )
                items.append(
                    (
                        file_bytes,
                        source,
                        base_name,
                        f_storage.filename or f"{base_name}.{source}",
                    )
                )

            rec, owner_token, dedup = svc.enqueue(
                kind="batch",
                items=items,
                target=target,
                options=options,
                idempotency_key=request.headers.get("Idempotency-Key"),
            )
            status_code = 200 if dedup else 202
            resp = jsonify(rec.to_public_dict(include_token=owner_token))
            if owner_token is not None:
                resp.headers[JOB_TOKEN_HEADER] = owner_token
            return resp, status_code
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/jobs/<job_id>", methods=["GET"])
    @limiter.limit(active_settings.ratelimit_formats)
    def job_status(job_id: str) -> Response | tuple[Response, int]:
        if not JOB_ID_RE.match(job_id):
            record_error_code("NOT_FOUND")
            return error_response("NOT_FOUND", "Job not found.")
        try:
            svc = _require_job_service()
            rec = svc.get_status(job_id, _extract_owner_token())
            return jsonify(rec.to_public_dict())
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/jobs/<job_id>/cancel", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def job_cancel(job_id: str) -> Response | tuple[Response, int]:
        if not JOB_ID_RE.match(job_id):
            record_error_code("NOT_FOUND")
            return error_response("NOT_FOUND", "Job not found.")
        try:
            svc = _require_job_service()
            rec = svc.cancel(job_id, _extract_owner_token())
            return jsonify(rec.to_public_dict())
        except Exception as exc:
            return map_conversion_exception(exc)

    @bp.route("/jobs/<job_id>/download", methods=["GET"])
    @limiter.limit(active_settings.ratelimit_formats)
    def job_download(job_id: str) -> Response | tuple[Response, int]:
        if not JOB_ID_RE.match(job_id):
            record_error_code("NOT_FOUND")
            return error_response("NOT_FOUND", "Job not found.")
        try:
            svc = _require_job_service()
            data, rec = svc.get_artifact(job_id, _extract_owner_token())
            return build_download_response(
                data,
                rec.output_filename or f"output.{rec.target_format}",
                rec.output_mimetype or "application/octet-stream",
                warnings=rec.warnings,
            )
        except Exception as exc:
            return map_conversion_exception(exc)

    return bp
