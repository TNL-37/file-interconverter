"""High-level async job queue facade (mode switching, idempotency, ownership)."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import hmac
import logging
import secrets
import threading
import time
from typing import Any
import uuid

from config import Config
from converters import convert_file as default_convert_file
from jobs.models import (
    JobRecord,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    TERMINAL_STATUSES,
)
from jobs.store import InMemoryJobStore, JobStore, RedisJobStore
from jobs.worker import execute_job, execute_redis_job
from services.processing import ConversionOptions
from validators import ValidationError

logger = logging.getLogger("file-interconverter")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _compute_idempotency_hash(
    *,
    kind: str,
    target: str,
    options: ConversionOptions,
    items: list[tuple[bytes, str, str, str]],
    client_key: str | None,
) -> str:
    hasher = hashlib.sha256()
    hasher.update(kind.encode("utf-8"))
    hasher.update(b"\x00")
    hasher.update(target.encode("utf-8"))
    hasher.update(b"\x00")
    if client_key and client_key.strip():
        hasher.update(b"key:")
        hasher.update(client_key.strip()[:128].encode("utf-8"))
    else:
        hasher.update(repr(asdict(options)).encode("utf-8"))
        for blob, source, _, orig_name in items:
            hasher.update(b"\x01")
            hasher.update(source.encode("utf-8"))
            hasher.update(b":")
            hasher.update(orig_name.encode("utf-8", errors="replace"))
            hasher.update(b":")
            hasher.update(hashlib.sha256(blob).digest())
    return hasher.hexdigest()


class JobQueueService:
    """Manages optional async conversion jobs in off, local, or redis mode."""

    def __init__(
        self,
        active_settings: Config,
        *,
        store: JobStore | None = None,
        convert_fn: Callable[..., tuple[bytes, str, str]] = default_convert_file,
        redis_queue: Any | None = None,
    ) -> None:
        self._settings = active_settings
        self._mode = (
            active_settings.queue_mode
            if active_settings.queue_mode in ("off", "local", "redis")
            else "off"
        )
        self._convert_fn = convert_fn
        self._lock = threading.RLock()
        self._futures: dict[str, Future[None]] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._redis_queue = redis_queue
        self._store: JobStore | None = store

        if self._mode == "local":
            if self._store is None:
                self._store = InMemoryJobStore()
            self._executor = ThreadPoolExecutor(
                max_workers=active_settings.queue_max_workers,
                thread_name_prefix="fi-async-job",
            )
        elif self._mode == "redis" and self._store is None:
            if not active_settings.redis_url:
                logger.warning("queue_mode_redis_missing_url")
                self._mode = "off"
            else:
                try:
                    import redis
                    from rq import Queue

                    conn = redis.from_url(active_settings.redis_url)
                    self._store = RedisJobStore(conn)
                    if self._redis_queue is None:
                        self._redis_queue = Queue(
                            active_settings.queue_name, connection=conn
                        )
                except Exception as exc:
                    logger.warning(
                        "queue_mode_redis_unavailable",
                        extra={"event": {"error_type": type(exc).__name__}},
                    )
                    self._mode = "off"

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def enabled(self) -> bool:
        return self._mode in ("local", "redis") and self._store is not None

    def _require_store(self) -> JobStore:
        if not self.enabled or self._store is None:
            raise ValidationError(
                "Asynchronous processing is not enabled on this server.",
                code="QUEUE_DISABLED",
            )
        return self._store

    def enqueue(
        self,
        *,
        kind: str,
        items: list[tuple[bytes, str, str, str]],
        target: str,
        options: ConversionOptions,
        idempotency_key: str | None = None,
    ) -> tuple[JobRecord, str | None, bool]:
        """Enqueue a conversion job and return (record, owner_token_or_None, deduplicated)."""
        store = self._require_store()
        store.cleanup_expired()

        idem_hash = _compute_idempotency_hash(
            kind=kind,
            target=target,
            options=options,
            items=items,
            client_key=idempotency_key,
        )
        with self._lock:
            existing = store.get_by_idempotency(idem_hash)
            if existing is not None:
                existing.deduplicated = True
                return existing, None, True

            if store.active_count() >= self._settings.queue_max_jobs:
                raise ValidationError(
                    "Job queue is full. Please retry shortly.",
                    code="SERVICE_BUSY",
                )

            job_id = uuid.uuid4().hex
            owner_token = secrets.token_urlsafe(24)
            now = time.time()
            ttl = self._settings.queue_job_ttl_sec
            record = JobRecord(
                job_id=job_id,
                kind=kind,
                target_format=target,
                owner_token_hash=_hash_token(owner_token),
                created_at=now,
                expires_at=now + ttl,
                max_retries=self._settings.queue_max_retries,
                idempotency_key=idem_hash,
            )
            store.save(record, ttl)
            store.bind_idempotency(idem_hash, job_id, ttl)

            if self._mode == "local":
                assert self._executor is not None
                fut = self._executor.submit(
                    execute_job,
                    store,
                    job_id,
                    items=items,
                    target=target,
                    options=options,
                    active_settings=self._settings,
                    convert_fn=self._convert_fn,
                )
                self._futures[job_id] = fut
                fut.add_done_callback(
                    lambda _f, jid=job_id: self._futures.pop(jid, None)
                )
            elif self._mode == "redis" and self._redis_queue is not None:
                self._redis_queue.enqueue(
                    execute_redis_job,
                    job_id,
                    self._settings.redis_url,
                    items,
                    target,
                    asdict(options),
                    job_id=job_id,
                )
            return record, owner_token, False

    def _verify_access(self, job_id: str, owner_token: str | None) -> JobRecord:
        store = self._require_store()
        store.cleanup_expired()
        rec = store.get(job_id)
        if rec is None:
            raise ValidationError("Job not found.", code="NOT_FOUND")
        if not owner_token or not hmac.compare_digest(
            rec.owner_token_hash, _hash_token(owner_token)
        ):
            raise ValidationError(
                "You do not have permission to access this job.",
                code="FORBIDDEN",
            )
        return rec

    def get_status(self, job_id: str, owner_token: str | None) -> JobRecord:
        """Return validated JobRecord after constant-time ownership check."""
        return self._verify_access(job_id, owner_token)

    def cancel(self, job_id: str, owner_token: str | None) -> JobRecord:
        """Request cancellation of a queued or in-flight job."""
        store = self._require_store()
        rec = self._verify_access(job_id, owner_token)
        if rec.status in TERMINAL_STATUSES:
            return rec
        rec.cancel_requested = True
        with self._lock:
            fut = self._futures.get(job_id)
            cancelled_before_start = bool(fut is not None and fut.cancel())
        if cancelled_before_start:
            rec.status = STATUS_CANCELLED
            rec.stage = "cancelled"
            rec.finished_at = time.time()
            store.delete_artifact(job_id)
        store.save(rec, self._settings.queue_job_ttl_sec)
        return rec

    def get_artifact(
        self, job_id: str, owner_token: str | None
    ) -> tuple[bytes, JobRecord]:
        """Return completed job bytes after checking ownership, status, and TTL."""
        store = self._require_store()
        rec = self._verify_access(job_id, owner_token)
        if rec.status != STATUS_COMPLETED:
            raise ValidationError(
                f"Job is not ready for download (status: {rec.status}).",
                code="VALIDATION_ERROR",
            )
        if rec.artifact_expired:
            raise ValidationError(
                "This job result has expired and was cleaned up.",
                code="JOB_EXPIRED",
            )
        data = store.load_artifact(job_id)
        if data is None:
            rec.artifact_expired = True
            store.save(rec, 60)
            raise ValidationError(
                "This job result has expired and was cleaned up.",
                code="JOB_EXPIRED",
            )
        return data, rec

    def metrics(self) -> dict[str, Any]:
        """Return aggregate queue status counts without private metadata."""
        if not self.enabled or self._store is None:
            return {"mode": self._mode, "enabled": False, "counts": {}}
        self._store.cleanup_expired()
        return {
            "mode": self._mode,
            "enabled": True,
            "counts": self._store.metrics_snapshot(),
        }

    def shutdown(self) -> None:
        """Stop local worker pool cleanly (used by tests/graceful shutdown)."""
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=False)
            self._executor = None
