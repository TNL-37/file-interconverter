"""Data models and status constants for optional asynchronous conversion jobs."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
import time
from typing import Any

JOB_ID_RE = re.compile(r"^[0-9a-f]{32}$")

STATUS_QUEUED = "queued"
STATUS_PROCESSING = "processing"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_CANCELLED = "cancelled"

TERMINAL_STATUSES: frozenset[str] = frozenset(
    {STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED}
)


@dataclass
class JobRecord:
    """Privacy-safe metadata describing one asynchronous conversion job."""

    job_id: str
    kind: str  # "single" | "batch"
    target_format: str
    owner_token_hash: str
    status: str = STATUS_QUEUED
    stage: str = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    expires_at: float = 0.0
    attempts: int = 0
    max_retries: int = 2
    cancel_requested: bool = False
    error_code: str | None = None
    error_message: str | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    output_filename: str | None = None
    output_mimetype: str | None = None
    output_size: int = 0
    artifact_expired: bool = False
    deduplicated: bool = False
    idempotency_key: str | None = None

    def queue_wait_ms(self) -> int | None:
        if self.started_at is None:
            return None
        return max(0, int((self.started_at - self.created_at) * 1000))

    def processing_ms(self) -> int | None:
        if self.started_at is None:
            return None
        end = self.finished_at if self.finished_at is not None else time.time()
        return max(0, int((end - self.started_at) * 1000))

    def to_public_dict(self, *, include_token: str | None = None) -> dict[str, Any]:
        """Serialize public status fields without secrets, tokens hashes, or paths."""
        payload: dict[str, Any] = {
            "job_id": self.job_id,
            "kind": self.kind,
            "target_format": self.target_format,
            "status": self.status,
            "stage": self.stage,
            "attempts": self.attempts,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "expires_at": self.expires_at,
            "queue_wait_ms": self.queue_wait_ms(),
            "processing_ms": self.processing_ms(),
            "warnings": list(self.warnings),
            "output_filename": self.output_filename,
            "output_size": self.output_size,
            "expired": self.artifact_expired,
            "deduplicated": self.deduplicated,
            "status_url": f"/jobs/{self.job_id}",
            "download_url": f"/jobs/{self.job_id}/download",
            "cancel_url": f"/jobs/{self.job_id}/cancel",
        }
        if self.error_code:
            payload["error"] = {
                "code": self.error_code,
                "message": self.error_message or "Conversion failed.",
            }
        else:
            payload["error"] = None
        if include_token is not None:
            payload["owner_token"] = include_token
        return payload
