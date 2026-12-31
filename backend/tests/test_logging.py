"""Unit and privacy tests for structured JSON logging and X-Request-ID."""

from __future__ import annotations

from io import BytesIO
import json
import logging
import re

import pytest

import app as app_module
from observability import (
    APP_LOGGER_NAME,
    REQUEST_ID_HEADER,
    JsonLogFormatter,
    sanitize_request_id,
    size_bucket,
)


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


@pytest.mark.parametrize(
    "num_bytes,expected",
    [
        (None, "none"),
        (-1, "none"),
        (0, "0B"),
        (512, "<1KB"),
        (1024, "1KB-100KB"),
        (200 * 1024, "100KB-1MB"),
        (2 * 1024 * 1024, "1MB-5MB"),
        (10 * 1024 * 1024, "5MB-15MB"),
        (20 * 1024 * 1024, ">15MB"),
    ],
)
def test_size_bucket_labels(num_bytes, expected):
    assert size_bucket(num_bytes) == expected


def test_sanitize_request_id_accepts_safe_and_replaces_unsafe():
    assert sanitize_request_id("req-123_ABC.1") == "req-123_ABC.1"
    for bad in (None, "", "bad\r\nid", "has spaces", "a" * 65, "semi;colon"):
        generated = sanitize_request_id(bad)
        assert re.fullmatch(r"[0-9a-f]{32}", generated)


def test_request_id_header_echoed_or_generated(client):
    ok = client.get("/health", headers={REQUEST_ID_HEADER: "trace-abc-01"})
    assert ok.status_code == 200
    assert ok.headers.get(REQUEST_ID_HEADER) == "trace-abc-01"

    invalid = client.get("/health", headers={REQUEST_ID_HEADER: "evil header;bad"})
    assert invalid.status_code == 200
    gen_id = invalid.headers.get(REQUEST_ID_HEADER, "")
    assert re.fullmatch(r"[0-9a-f]{32}", gen_id)

    missing = client.get("/no-such-endpoint")
    assert missing.status_code == 404
    assert re.fullmatch(r"[0-9a-f]{32}", missing.headers.get(REQUEST_ID_HEADER, ""))


def _parse_app_json_logs(caplog) -> list[dict]:
    formatter = JsonLogFormatter()
    parsed: list[dict] = []
    for record in caplog.records:
        if record.name == APP_LOGGER_NAME:
            raw = formatter.format(record)
            parsed.append(json.loads(raw))
    return parsed


def test_structured_json_log_fields_on_convert_success_and_error(client, caplog):
    with caplog.at_level(logging.INFO, logger=APP_LOGGER_NAME):
        resp_ok = client.post(
            "/convert",
            headers={REQUEST_ID_HEADER: "req-ok-1"},
            data={
                "file": (BytesIO(b"hello world"), "sample.txt"),
                "target_format": "pdf",
            },
            content_type="multipart/form-data",
        )
        assert resp_ok.status_code == 200

        resp_err = client.post(
            "/convert",
            headers={REQUEST_ID_HEADER: "req-err-2"},
            data={
                "file": (BytesIO(b"not a pdf"), "fake.pdf"),
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        assert resp_err.status_code == 400

    entries = _parse_app_json_logs(caplog)
    by_id = {e["request_id"]: e for e in entries if e["message"] == "request_completed"}

    ok_log = by_id["req-ok-1"]
    assert ok_log["timestamp"].endswith("Z")
    assert ok_log["route"] == "/convert"
    assert ok_log["source_format"] == "txt"
    assert ok_log["target_format"] == "pdf"
    assert ok_log["conversion"] == "txt->pdf"
    assert ok_log["size_bucket"] == "<1KB"
    assert isinstance(ok_log["duration_ms"], int) and ok_log["duration_ms"] >= 0
    assert ok_log["outcome"] == "ok"
    assert ok_log["error_code"] is None
    assert ok_log["status_code"] == 200

    err_log = by_id["req-err-2"]
    assert err_log["route"] == "/convert"
    assert err_log["target_format"] == "txt"
    assert err_log["size_bucket"] == "<1KB"
    assert err_log["outcome"] == "error"
    assert err_log["error_code"] == "CONTENT_MISMATCH"
    assert err_log["status_code"] == 400


def test_logs_never_contain_filenames_contents_extensions_or_raw_exceptions(
    client, caplog, monkeypatch
):
    secret_name = "TOP_SECRET_PASSPORT_FILE_123"
    secret_body = b"CONFIDENTIAL_SALARY_BODY_456"
    secret_ext = "SECRET_EXT_888"
    secret_exc = "RAW_EXCEPTION_SECRET_777"
    secret_path = "SECRET_URL_PATH_999.pdf"

    with caplog.at_level(logging.INFO, logger=APP_LOGGER_NAME):
        client.post(
            "/convert",
            data={
                "file": (BytesIO(secret_body), f"{secret_name}.txt"),
                "target_format": "pdf",
            },
            content_type="multipart/form-data",
        )
        client.post(
            "/convert",
            data={
                "file": (BytesIO(secret_body), f"{secret_name}.{secret_ext}"),
                "target_format": "pdf",
            },
            content_type="multipart/form-data",
        )
        client.post(
            "/convert-batch",
            data={
                "files": [
                    (BytesIO(secret_body), f"{secret_name}_a.txt"),
                    (BytesIO(b"bad"), f"{secret_name}_b.pdf"),
                ],
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        client.post(
            "/merge",
            data={
                "files": [
                    (BytesIO(secret_body), f"{secret_name}_1.txt"),
                    (BytesIO(secret_body), f"{secret_name}_2.txt"),
                ],
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        client.get(f"/{secret_path}")

        def _boom(*_args, **_kwargs):
            raise RuntimeError(secret_exc)

        monkeypatch.setattr(app_module, "convert_file", _boom)
        resp_crash = client.post(
            "/convert",
            data={
                "file": (BytesIO(secret_body), f"{secret_name}_crash.txt"),
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        assert resp_crash.status_code == 500

    formatter = JsonLogFormatter()
    all_json_lines = [
        formatter.format(r) for r in caplog.records if r.name == APP_LOGGER_NAME
    ]
    assert len(all_json_lines) >= 6
    combined = "\n".join(all_json_lines) + "\n" + caplog.text

    for forbidden in (
        secret_name,
        secret_body.decode("utf-8"),
        secret_ext,
        secret_exc,
        secret_path,
    ):
        assert forbidden not in combined


def test_json_formatter_strips_exc_info_message_to_error_type():
    formatter = JsonLogFormatter()
    try:
        raise ValueError("LEAK_PASSWORD_VALUE")
    except ValueError:
        import sys

        record = logging.LogRecord(
            name=APP_LOGGER_NAME,
            level=logging.ERROR,
            pathname=__file__,
            lineno=1,
            msg="failed",
            args=(),
            exc_info=sys.exc_info(),
        )
    line = formatter.format(record)
    parsed = json.loads(line)
    assert parsed["error_type"] == "ValueError"
    assert "LEAK_PASSWORD_VALUE" not in line
