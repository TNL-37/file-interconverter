"""Job metadata and expiring temporary artifact stores (in-memory & Redis)."""

from __future__ import annotations

import atexit
from abc import ABC, abstractmethod
import base64
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
from typing import Any

from jobs.models import (
    JOB_ID_RE,
    JobRecord,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_PROCESSING,
    STATUS_QUEUED,
    TERMINAL_STATUSES,
)


def _record_to_json(rec: JobRecord) -> str:
    return json.dumps(
        {
            "job_id": rec.job_id,
            "kind": rec.kind,
            "target_format": rec.target_format,
            "owner_token_hash": rec.owner_token_hash,
            "status": rec.status,
            "stage": rec.stage,
            "created_at": rec.created_at,
            "started_at": rec.started_at,
            "finished_at": rec.finished_at,
            "expires_at": rec.expires_at,
            "attempts": rec.attempts,
            "max_retries": rec.max_retries,
            "cancel_requested": rec.cancel_requested,
            "error_code": rec.error_code,
            "error_message": rec.error_message,
            "warnings": rec.warnings,
            "output_filename": rec.output_filename,
            "output_mimetype": rec.output_mimetype,
            "output_size": rec.output_size,
            "artifact_expired": rec.artifact_expired,
            "idempotency_key": rec.idempotency_key,
        },
        separators=(",", ":"),
    )


def _record_from_json(raw: str | bytes) -> JobRecord:
    text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
    data = json.loads(text)
    return JobRecord(**data)


class JobStore(ABC):
    """Abstract storage interface for async job state and output artifacts."""

    @abstractmethod
    def save(self, record: JobRecord, ttl_sec: int) -> None:
        """Persist or overwrite job metadata."""

    @abstractmethod
    def get(self, job_id: str) -> JobRecord | None:
        """Return a JobRecord snapshot if present."""

    @abstractmethod
    def get_by_idempotency(self, idem_key: str) -> JobRecord | None:
        """Return an existing live JobRecord matching an idempotency key."""

    @abstractmethod
    def bind_idempotency(self, idem_key: str, job_id: str, ttl_sec: int) -> None:
        """Associate an idempotency key with a job ID until expiration."""

    @abstractmethod
    def store_artifact(self, job_id: str, data: bytes, ttl_sec: int) -> None:
        """Store completed output bytes with expiration."""

    @abstractmethod
    def load_artifact(self, job_id: str) -> bytes | None:
        """Read completed output bytes if still retained."""

    @abstractmethod
    def delete_artifact(self, job_id: str) -> None:
        """Delete any stored output bytes for a job."""

    @abstractmethod
    def cleanup_expired(self) -> int:
        """Remove expired artifacts/stale entries and return count cleaned."""

    @abstractmethod
    def metrics_snapshot(self) -> dict[str, int]:
        """Return aggregate status counts without job IDs or filenames."""

    @abstractmethod
    def active_count(self) -> int:
        """Return count of non-expired queued/processing jobs."""


class InMemoryJobStore(JobStore):
    """Thread-safe metadata store with disk-backed temporary artifacts."""

    def __init__(self, artifact_dir: str | None = None) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[str, JobRecord] = {}
        self._idem: dict[str, tuple[str, float]] = {}
        self._artifact_exp: dict[str, float] = {}
        self._owns_dir = artifact_dir is None
        self._artifact_dir = Path(
            artifact_dir
            if artifact_dir is not None
            else tempfile.mkdtemp(prefix="fi_jobs_")
        )
        self._artifact_dir.mkdir(parents=True, exist_ok=True)
        if self._owns_dir:
            atexit.register(self.shutdown)

    def _artifact_path(self, job_id: str) -> Path:
        if not JOB_ID_RE.match(job_id):
            raise ValueError("Invalid job_id format.")
        return self._artifact_dir / f"{job_id}.bin"

    def shutdown(self) -> None:
        """Remove temporary artifact directory created by this store."""
        if self._owns_dir and self._artifact_dir.exists():
            shutil.rmtree(self._artifact_dir, ignore_errors=True)

    def save(self, record: JobRecord, ttl_sec: int) -> None:
        del ttl_sec
        with self._lock:
            self._jobs[record.job_id] = JobRecord(**vars(record))

    def get(self, job_id: str) -> JobRecord | None:
        with self._lock:
            rec = self._jobs.get(job_id)
            if rec is None:
                return None
            return JobRecord(**vars(rec))

    def get_by_idempotency(self, idem_key: str) -> JobRecord | None:
        now = time.time()
        with self._lock:
            entry = self._idem.get(idem_key)
            if entry is None:
                return None
            job_id, exp = entry
            if now >= exp:
                self._idem.pop(idem_key, None)
                return None
            rec = self._jobs.get(job_id)
            if rec is None or rec.artifact_expired or rec.status == STATUS_CANCELLED:
                return None
            return JobRecord(**vars(rec))

    def bind_idempotency(self, idem_key: str, job_id: str, ttl_sec: int) -> None:
        with self._lock:
            self._idem[idem_key] = (job_id, time.time() + max(1, ttl_sec))

    def store_artifact(self, job_id: str, data: bytes, ttl_sec: int) -> None:
        path = self._artifact_path(job_id)
        path.write_bytes(data)
        with self._lock:
            self._artifact_exp[job_id] = time.time() + max(1, ttl_sec)

    def load_artifact(self, job_id: str) -> bytes | None:
        path = self._artifact_path(job_id)
        with self._lock:
            exp = self._artifact_exp.get(job_id)
            if exp is not None and time.time() >= exp:
                self.delete_artifact(job_id)
                rec = self._jobs.get(job_id)
                if rec is not None:
                    rec.artifact_expired = True
                return None
            if not path.exists():
                return None
            return path.read_bytes()

    def delete_artifact(self, job_id: str) -> None:
        try:
            path = self._artifact_path(job_id)
        except ValueError:
            return
        with self._lock:
            self._artifact_exp.pop(job_id, None)
            if path.exists():
                try:
                    path.unlink()
                except OSError:
                    pass

    def cleanup_expired(self) -> int:
        now = time.time()
        cleaned = 0
        with self._lock:
            for idem_key, (_, exp) in list(self._idem.items()):
                if now >= exp:
                    self._idem.pop(idem_key, None)

            for job_id, rec in list(self._jobs.items()):
                if rec.expires_at > 0 and now >= rec.expires_at:
                    if not rec.artifact_expired:
                        self.delete_artifact(job_id)
                        rec.artifact_expired = True
                        cleaned += 1
                    # Drop very old terminal records (past 2x TTL margin)
                    if rec.status in TERMINAL_STATUSES and now >= rec.expires_at + 300:
                        self._jobs.pop(job_id, None)
        return cleaned

    def metrics_snapshot(self) -> dict[str, int]:
        counts = {
            STATUS_QUEUED: 0,
            STATUS_PROCESSING: 0,
            STATUS_COMPLETED: 0,
            STATUS_FAILED: 0,
            STATUS_CANCELLED: 0,
        }
        with self._lock:
            for rec in self._jobs.values():
                if rec.status in counts:
                    counts[rec.status] += 1
        return counts

    def active_count(self) -> int:
        with self._lock:
            return sum(
                1
                for rec in self._jobs.values()
                if rec.status in (STATUS_QUEUED, STATUS_PROCESSING)
            )


class RedisJobStore(JobStore):
    """Redis-backed job store for multi-worker/distributed deployments."""

    def __init__(self, redis_client: Any, *, key_prefix: str = "fi:job:") -> None:
        self._client = redis_client
        self._prefix = key_prefix

    def _meta_key(self, job_id: str) -> str:
        return f"{self._prefix}{job_id}:meta"

    def _artifact_key(self, job_id: str) -> str:
        return f"{self._prefix}{job_id}:artifact"

    def _idem_key(self, idem_key: str) -> str:
        return f"{self._prefix}idem:{idem_key}"

    def _index_key(self) -> str:
        return f"{self._prefix}index"

    def save(self, record: JobRecord, ttl_sec: int) -> None:
        ttl = max(1, int(ttl_sec))
        # Retain metadata slightly longer than artifact so clients observe expired state
        meta_ttl = ttl + 300
        self._client.set(
            self._meta_key(record.job_id), _record_to_json(record), ex=meta_ttl
        )
        if hasattr(self._client, "sadd"):
            self._client.sadd(self._index_key(), record.job_id)

    def get(self, job_id: str) -> JobRecord | None:
        raw = self._client.get(self._meta_key(job_id))
        if raw is None:
            return None
        return _record_from_json(raw)

    def get_by_idempotency(self, idem_key: str) -> JobRecord | None:
        raw_id = self._client.get(self._idem_key(idem_key))
        if raw_id is None:
            return None
        job_id = raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
        rec = self.get(job_id)
        if rec is None or rec.artifact_expired or rec.status == STATUS_CANCELLED:
            return None
        return rec

    def bind_idempotency(self, idem_key: str, job_id: str, ttl_sec: int) -> None:
        self._client.set(self._idem_key(idem_key), job_id, ex=max(1, int(ttl_sec)))

    def store_artifact(self, job_id: str, data: bytes, ttl_sec: int) -> None:
        encoded = base64.b64encode(data).decode("ascii")
        self._client.set(self._artifact_key(job_id), encoded, ex=max(1, int(ttl_sec)))

    def load_artifact(self, job_id: str) -> bytes | None:
        raw = self._client.get(self._artifact_key(job_id))
        if raw is None:
            return None
        text = raw.decode("ascii") if isinstance(raw, bytes) else str(raw)
        return base64.b64decode(text)

    def delete_artifact(self, job_id: str) -> None:
        self._client.delete(self._artifact_key(job_id))

    def cleanup_expired(self) -> int:
        if not hasattr(self._client, "smembers"):
            return 0
        cleaned = 0
        now = time.time()
        members = self._client.smembers(self._index_key()) or set()
        for raw_id in list(members):
            job_id = (
                raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
            )
            rec = self.get(job_id)
            if rec is None:
                if hasattr(self._client, "srem"):
                    self._client.srem(self._index_key(), job_id)
                continue
            if (
                rec.expires_at > 0
                and now >= rec.expires_at
                and not rec.artifact_expired
            ):
                self.delete_artifact(job_id)
                rec.artifact_expired = True
                self.save(rec, ttl_sec=60)
                cleaned += 1
        return cleaned

    def metrics_snapshot(self) -> dict[str, int]:
        counts = {
            STATUS_QUEUED: 0,
            STATUS_PROCESSING: 0,
            STATUS_COMPLETED: 0,
            STATUS_FAILED: 0,
            STATUS_CANCELLED: 0,
        }
        if not hasattr(self._client, "smembers"):
            return counts
        for raw_id in self._client.smembers(self._index_key()) or set():
            job_id = (
                raw_id.decode("utf-8") if isinstance(raw_id, bytes) else str(raw_id)
            )
            rec = self.get(job_id)
            if rec is not None and rec.status in counts:
                counts[rec.status] += 1
        return counts

    def active_count(self) -> int:
        snap = self.metrics_snapshot()
        return snap[STATUS_QUEUED] + snap[STATUS_PROCESSING]
