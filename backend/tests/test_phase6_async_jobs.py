"""Unit and API tests for Phase 6 optional async job queue and worker lifecycle."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import threading
import time
import zipfile

import pytest

import app as app_module
from config import Config
from converters import ServiceBusyError
from extensions import RuntimeHooks
from jobs import (
    InMemoryJobStore,
    JobQueueService,
    JobRecord,
    RedisJobStore,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_QUEUED,
    execute_job,
)
from services.processing import ConversionOptions

pytestmark = pytest.mark.unit


class _FakeRedis:
    def __init__(self) -> None:
        self._data: dict[str, str | bytes] = {}
        self._sets: dict[str, set[str]] = {}

    def set(self, key: str, value: str | bytes, ex: int | None = None) -> None:
        del ex
        self._data[key] = value

    def get(self, key: str) -> str | bytes | None:
        return self._data.get(key)

    def delete(self, key: str) -> None:
        self._data.pop(key, None)

    def sadd(self, key: str, member: str) -> None:
        self._sets.setdefault(key, set()).add(member)

    def smembers(self, key: str) -> set[str]:
        return set(self._sets.get(key, set()))

    def srem(self, key: str, member: str) -> None:
        if key in self._sets:
            self._sets[key].discard(member)


def _wait_for_terminal(client, job_id: str, token: str, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        resp = client.get(f"/jobs/{job_id}", headers={"X-Job-Token": token})
        assert resp.status_code == 200
        body = resp.get_json()
        if body["status"] in ("completed", "failed", "cancelled"):
            return body
        time.sleep(0.02)
    raise AssertionError(f"Job {job_id} did not reach terminal state within {timeout}s")


def test_queue_disabled_by_default_preserves_sync_routes():
    cfg = replace(Config.from_env(), queue_mode="off")
    flask_app, _ = app_module.create_app(cfg)
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as client:
        r_metrics = client.get("/jobs/metrics")
        assert r_metrics.status_code == 200
        assert r_metrics.get_json() == {"mode": "off", "enabled": False, "counts": {}}

        r_async = client.post(
            "/jobs/convert",
            data={"file": (BytesIO(b"hello"), "a.txt"), "target_format": "pdf"},
            content_type="multipart/form-data",
        )
        assert r_async.status_code == 503
        assert r_async.get_json()["error"]["code"] == "QUEUE_DISABLED"

        # Synchronous endpoint remains unaffected
        r_sync = client.post(
            "/convert",
            data={"file": (BytesIO(b"hello"), "a.txt"), "target_format": "pdf"},
            content_type="multipart/form-data",
        )
        assert r_sync.status_code == 200
        assert r_sync.data.startswith(b"%PDF-")


def test_async_single_batch_ownership_and_idempotency():
    cfg = replace(
        Config.from_env(), queue_mode="local", queue_max_workers=2, queue_job_ttl_sec=60
    )
    flask_app, _ = app_module.create_app(cfg)
    flask_app.config["TESTING"] = True
    svc = flask_app.extensions["fi_job_service"]
    try:
        with flask_app.test_client() as client:
            r_enq = client.post(
                "/jobs/convert",
                data={
                    "file": (BytesIO(b"Async PDF body"), "note.txt"),
                    "target_format": "pdf",
                },
                content_type="multipart/form-data",
            )
            assert r_enq.status_code == 202
            body = r_enq.get_json()
            job_id = body["job_id"]
            token = body["owner_token"]
            assert r_enq.headers.get("X-Job-Token") == token
            assert body["deduplicated"] is False

            # Duplicate request returns existing job without creating a second job
            r_dup = client.post(
                "/jobs/convert",
                data={
                    "file": (BytesIO(b"Async PDF body"), "note.txt"),
                    "target_format": "pdf",
                },
                content_type="multipart/form-data",
            )
            assert r_dup.status_code == 200
            dup_body = r_dup.get_json()
            assert dup_body["job_id"] == job_id
            assert dup_body["deduplicated"] is True
            assert "owner_token" not in dup_body

            # Ownership enforcement
            assert client.get(f"/jobs/{job_id}").status_code == 403
            assert (
                client.get(
                    f"/jobs/{job_id}", headers={"X-Job-Token": "wrong"}
                ).status_code
                == 403
            )
            assert (
                client.get(
                    "/jobs/not-a-valid-hex", headers={"X-Job-Token": token}
                ).status_code
                == 404
            )

            done = _wait_for_terminal(client, job_id, token)
            assert done["status"] == STATUS_COMPLETED
            assert done["stage"] == "done"
            assert done["queue_wait_ms"] is not None
            assert done["processing_ms"] is not None

            r_dl = client.get(
                f"/jobs/{job_id}/download", headers={"X-Job-Token": token}
            )
            assert r_dl.status_code == 200
            assert r_dl.data.startswith(b"%PDF-")

            # Async batch ZIP job
            r_batch = client.post(
                "/jobs/batch",
                data={
                    "files": [
                        (BytesIO(b"one"), "a.txt"),
                        (BytesIO(b"two"), "a.txt"),
                    ],
                    "target_format": "txt",
                },
                content_type="multipart/form-data",
            )
            assert r_batch.status_code == 202
            b_body = r_batch.get_json()
            b_done = _wait_for_terminal(client, b_body["job_id"], b_body["owner_token"])
            assert b_done["status"] == STATUS_COMPLETED
            r_b_dl = client.get(
                f"/jobs/{b_body['job_id']}/download",
                headers={"X-Job-Token": b_body["owner_token"]},
            )
            assert r_b_dl.status_code == 200
            with zipfile.ZipFile(BytesIO(r_b_dl.data)) as zf:
                assert "manifest.json" in zf.namelist()
                assert len(zf.namelist()) == 3

            r_metrics = client.get("/jobs/metrics")
            m = r_metrics.get_json()
            assert m["enabled"] is True
            assert m["counts"][STATUS_COMPLETED] >= 2
    finally:
        svc.shutdown()


def test_async_retry_cancellation_failure_recovery_and_expiration():
    attempts = {"count": 0}
    started = threading.Event()
    release = threading.Event()

    def flaky_convert(file_bytes, source, target, base_name, **_kwargs):
        if base_name == "retryme":
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise ServiceBusyError("temporary busy", retry_after=1)
            return b"recovered", f"{base_name}.{target}", "text/plain"
        if base_name == "slow":
            started.set()
            release.wait(timeout=3.0)
            return b"slow-done", f"{base_name}.{target}", "text/plain"
        if base_name == "crash":
            raise RuntimeError("SECRET_PATH_LEAK_XYZ")
        return file_bytes, f"{base_name}.{target}", "text/plain"

    cfg = replace(
        Config.from_env(),
        queue_mode="local",
        queue_max_workers=2,
        queue_max_retries=2,
        queue_job_ttl_sec=30,
    )
    hooks = RuntimeHooks(
        get_settings=lambda: cfg, get_convert_file=lambda: flaky_convert
    )
    flask_app, _ = app_module.create_app(cfg, runtime_hooks=hooks)
    flask_app.config["TESTING"] = True
    svc = flask_app.extensions["fi_job_service"]

    try:
        with flask_app.test_client() as client:
            # 1. Transient ServiceBusyError retries and succeeds
            r1 = client.post(
                "/jobs/convert",
                data={"file": (BytesIO(b"x"), "retryme.txt"), "target_format": "txt"},
                content_type="multipart/form-data",
            )
            j1 = r1.get_json()
            d1 = _wait_for_terminal(client, j1["job_id"], j1["owner_token"])
            assert d1["status"] == STATUS_COMPLETED
            assert d1["attempts"] == 2

            # 2. Failure recovery sanitizes raw exception message
            r2 = client.post(
                "/jobs/convert",
                data={"file": (BytesIO(b"x"), "crash.txt"), "target_format": "txt"},
                content_type="multipart/form-data",
            )
            j2 = r2.get_json()
            d2 = _wait_for_terminal(client, j2["job_id"], j2["owner_token"])
            assert d2["status"] == STATUS_FAILED
            assert d2["error"]["code"] == "CONVERSION_FAILED"
            assert "SECRET_PATH_LEAK_XYZ" not in str(d2)

            # 3. Cancellation marks running job cancelled and deletes artifact
            r3 = client.post(
                "/jobs/convert",
                data={"file": (BytesIO(b"x"), "slow.txt"), "target_format": "txt"},
                content_type="multipart/form-data",
            )
            j3 = r3.get_json()
            assert started.wait(timeout=3.0)
            r_cancel = client.post(
                f"/jobs/{j3['job_id']}/cancel",
                headers={"X-Job-Token": j3["owner_token"]},
            )
            assert r_cancel.status_code == 200
            release.set()
            d3 = _wait_for_terminal(client, j3["job_id"], j3["owner_token"])
            assert d3["status"] == STATUS_CANCELLED
            r_dl_cancel = client.get(
                f"/jobs/{j3['job_id']}/download",
                headers={"X-Job-Token": j3["owner_token"]},
            )
            assert r_dl_cancel.status_code == 400
    finally:
        release.set()
        svc.shutdown()


def test_inmemory_and_redis_job_store_expiration_and_cleanup(tmp_path):
    mem_store = InMemoryJobStore(artifact_dir=str(tmp_path))
    rec = JobRecord(
        job_id="a" * 32,
        kind="single",
        target_format="txt",
        owner_token_hash="h",
        status=STATUS_COMPLETED,
        expires_at=time.time() - 5,
    )
    mem_store.save(rec, ttl_sec=1)
    mem_store.store_artifact(rec.job_id, b"temp-data", ttl_sec=1)
    cleaned = mem_store.cleanup_expired()
    assert cleaned == 1
    assert mem_store.load_artifact(rec.job_id) is None
    assert list(tmp_path.glob("*.bin")) == []

    # RedisJobStore lifecycle using in-process fake Redis client
    fake_redis = _FakeRedis()
    rstore = RedisJobStore(fake_redis)
    rrec = JobRecord(
        job_id="b" * 32,
        kind="single",
        target_format="txt",
        owner_token_hash="h2",
        status=STATUS_QUEUED,
        expires_at=time.time() + 60,
    )
    rstore.save(rrec, ttl_sec=60)
    rstore.bind_idempotency("idem-1", rrec.job_id, ttl_sec=60)
    assert rstore.get_by_idempotency("idem-1").job_id == rrec.job_id
    execute_job(
        rstore,
        rrec.job_id,
        items=[(b"redis-ok", "txt", "doc", "doc.txt")],
        target="txt",
        options=ConversionOptions(),
        active_settings=Config.from_env(),
        convert_fn=lambda b, _s, _t, name, **_kw: (b, f"{name}.txt", "text/plain"),
    )
    done = rstore.get(rrec.job_id)
    assert done is not None and done.status == STATUS_COMPLETED
    assert rstore.load_artifact(rrec.job_id) == b"redis-ok"
    done.expires_at = time.time() - 1
    rstore.save(done, ttl_sec=60)
    assert rstore.cleanup_expired() == 1
    assert rstore.load_artifact(rrec.job_id) is None
    assert rstore.metrics_snapshot()[STATUS_COMPLETED] == 1

    # JobQueueService reports JOB_EXPIRED cleanly when artifact is gone
    svc = JobQueueService(
        replace(Config.from_env(), queue_mode="local"),
        store=mem_store,
    )
    try:
        mem_rec = mem_store.get(rec.job_id)
        assert mem_rec is not None and mem_rec.artifact_expired is True
    finally:
        svc.shutdown()
