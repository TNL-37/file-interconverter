"""Unit and API tests for batch/merge budgets, manifest.json, and concurrency limits."""

from dataclasses import replace
import importlib.util
from io import BytesIO
import json
from pathlib import Path
import zipfile

from PIL import Image
import pytest

import app as app_module
from converters import office as office_module


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_png(color=(10, 120, 220)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (24, 24), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _make_zip_bomb() -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"\x00" * (10 * 1024 * 1024))
    return buf.getvalue()


def test_batch_partial_failure_returns_zip_and_manifest(client):
    resp = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(_make_png()), "good.png"),
                (BytesIO(b"not a real pdf"), "bad.pdf"),
                (BytesIO(_make_zip_bomb()), "bomb.docx"),
            ],
            "target_format": "jpeg",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    with zipfile.ZipFile(BytesIO(resp.data)) as zf:
        assert sorted(zf.namelist()) == ["good.jpeg", "manifest.json"]
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))

    assert manifest["target_format"] == "jpeg"
    assert manifest["total"] == 3
    assert manifest["succeeded"] == 1
    assert manifest["failed"] == 2
    by_idx = {item["index"]: item for item in manifest["items"]}
    assert by_idx[1]["status"] == "ok"
    assert by_idx[1]["output_file"] == "good.jpeg"
    assert by_idx[2]["status"] == "error"
    assert by_idx[2]["error_code"] == "CONTENT_MISMATCH"
    assert by_idx[3]["status"] == "error"
    assert by_idx[3]["error_code"] == "ZIP_BOMB"


def test_batch_enforces_total_upload_size_cap(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "settings",
        replace(app_module.settings, max_batch_total_mb=1),
    )
    big_chunk = b"a" * (600 * 1024)
    resp = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(big_chunk), "one.txt"),
                (BytesIO(big_chunk), "two.txt"),
            ],
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 413
    assert resp.get_json()["error"]["code"] == "FILE_TOO_LARGE"


def test_merge_enforces_total_upload_size_cap(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "settings",
        replace(app_module.settings, max_batch_total_mb=1),
    )
    big_chunk = b"b" * (600 * 1024)
    resp = client.post(
        "/merge",
        data={
            "files": [
                (BytesIO(big_chunk), "one.txt"),
                (BytesIO(big_chunk), "two.txt"),
            ],
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 413
    assert resp.get_json()["error"]["code"] == "FILE_TOO_LARGE"


def test_batch_respects_global_deadline_and_marks_remaining_timeout(
    client, monkeypatch
):
    monkeypatch.setattr(
        app_module,
        "settings",
        replace(app_module.settings, batch_budget_sec=5),
    )
    calls = iter([100.0, 100.5, 106.0])
    monkeypatch.setattr(app_module.time, "monotonic", lambda: next(calls))

    resp = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(b"hello"), "first.txt"),
                (BytesIO(b"world"), "second.txt"),
            ],
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    with zipfile.ZipFile(BytesIO(resp.data)) as zf:
        assert sorted(zf.namelist()) == ["first.txt", "manifest.json"]
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))

    assert manifest["succeeded"] == 1
    assert manifest["failed"] == 1
    assert manifest["items"][0]["status"] == "ok"
    assert manifest["items"][1]["status"] == "error"
    assert manifest["items"][1]["error_code"] == "TIMEOUT"


def test_merge_returns_504_when_budget_expired(client, monkeypatch):
    monkeypatch.setattr(
        app_module,
        "settings",
        replace(app_module.settings, merge_budget_sec=0),
    )
    resp = client.post(
        "/merge",
        data={
            "files": [
                (BytesIO(b"one"), "a.txt"),
                (BytesIO(b"two"), "b.txt"),
            ],
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 504
    assert resp.get_json()["error"]["code"] == "TIMEOUT"


def test_libreoffice_semaphore_returns_503_with_retry_after(client, monkeypatch):
    monkeypatch.setattr(
        office_module,
        "settings",
        replace(
            office_module.settings,
            libreoffice_acquire_timeout_sec=0.05,
            libreoffice_retry_after_sec=7,
        ),
    )
    sem = office_module.get_libreoffice_semaphore()
    assert sem.acquire(blocking=False)
    try:
        resp = client.post(
            "/convert",
            data={
                "file": (BytesIO(b"hello"), "note.txt"),
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        assert "Retry-After" not in resp.headers

        with pytest.raises(office_module.ServiceBusyError) as exc_info:
            office_module.convert_with_libreoffice(b"x", "docx", "pdf")
        assert exc_info.value.retry_after == 7

        def _raise_busy(*_args, **_kwargs):
            raise office_module.ServiceBusyError("busy", retry_after=7)

        monkeypatch.setattr(app_module, "convert_file", _raise_busy)
        busy_resp = client.post(
            "/convert",
            data={
                "file": (BytesIO(b"hello"), "note.txt"),
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        assert busy_resp.status_code == 503
        assert busy_resp.get_json()["error"]["code"] == "SERVICE_BUSY"
        assert busy_resp.headers.get("Retry-After") == "7"
    finally:
        sem.release()


def test_gunicorn_conf_and_dockerfile_wire_budgets():
    backend_dir = Path(__file__).resolve().parents[1]
    conf_path = backend_dir / "gunicorn.conf.py"
    spec = importlib.util.spec_from_file_location("gunicorn_conf", conf_path)
    assert spec is not None and spec.loader is not None
    conf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conf)

    assert conf.workers >= 1
    assert conf.threads >= 1
    assert conf.timeout >= 120
    assert conf.max_requests >= 1
    assert app_module.settings.batch_budget_sec < conf.timeout
    assert app_module.settings.merge_budget_sec < conf.timeout
    assert hasattr(conf, "worker_tmp_dir")

    dockerfile = (backend_dir / "Dockerfile").read_text(encoding="utf-8")
    assert "gunicorn.conf.py" in dockerfile
