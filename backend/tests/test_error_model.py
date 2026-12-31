"""Tests for the stable error envelope and every documented error code."""

from __future__ import annotations

from io import BytesIO
import zipfile

from pypdf import PdfWriter
import pytest

import app as app_module
from config import settings
from converters import ConversionTimeoutError, ServiceBusyError
from errors import ERROR_CATALOG, error_response
from validators import ValidationError, validate_file_content


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _assert_error_envelope(resp, expected_status: int, expected_code: str) -> dict:
    assert resp.status_code == expected_status
    body = resp.get_json()
    assert isinstance(body, dict)
    assert set(body.keys()) == {"error"}
    err = body["error"]
    assert isinstance(err, dict)
    assert set(err.keys()) == {"code", "message"}
    assert err["code"] == expected_code
    assert err["code"] in ERROR_CATALOG
    assert isinstance(err["message"], str) and err["message"].strip()
    return body


def _make_pdf(pages: int = 1, password: str | None = None) -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if password is not None:
        writer.encrypt(password, algorithm="RC4-128")
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_zip_bomb() -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"\x00" * (10 * 1024 * 1024))
    return buf.getvalue()


def test_error_catalog_entries_are_well_formed():
    expected_codes = {
        "VALIDATION_ERROR",
        "UNSUPPORTED_FORMAT",
        "CONTENT_MISMATCH",
        "ZIP_BOMB",
        "PDF_PASSWORD_REQUIRED",
        "PDF_PASSWORD_INVALID",
        "TOO_MANY_PAGES",
        "FILE_TOO_LARGE",
        "NOT_FOUND",
        "METHOD_NOT_ALLOWED",
        "RATE_LIMITED",
        "SERVICE_BUSY",
        "TIMEOUT",
        "CONVERSION_FAILED",
        "INTERNAL_ERROR",
    }
    assert expected_codes.issubset(ERROR_CATALOG.keys())
    for status, msg in ERROR_CATALOG.values():
        assert isinstance(status, int) and 400 <= status <= 599
        assert isinstance(msg, str) and msg.strip()


def test_unknown_code_falls_back_to_internal_error():
    with app_module.app.app_context():
        resp, status = error_response("SOME_UNLISTED_CODE", "")
    assert status == 500
    body = resp.get_json()
    assert body == {
        "error": {
            "code": "INTERNAL_ERROR",
            "message": ERROR_CATALOG["INTERNAL_ERROR"][1],
        }
    }


def test_validation_error_missing_file(client):
    resp = client.post(
        "/convert",
        data={"target_format": "pdf"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(resp, 400, "VALIDATION_ERROR")


def test_unsupported_format_target_and_source_do_not_reflect_input(client):
    resp_target = client.post(
        "/convert",
        data={"file": (BytesIO(b"hi"), "a.txt"), "target_format": "exe_secret"},
        content_type="multipart/form-data",
    )
    body = _assert_error_envelope(resp_target, 400, "UNSUPPORTED_FORMAT")
    assert "exe_secret" not in body["error"]["message"]

    resp_source = client.post(
        "/convert",
        data={"file": (BytesIO(b"hi"), "a.weirdext"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    body_src = _assert_error_envelope(resp_source, 400, "UNSUPPORTED_FORMAT")
    assert "weirdext" not in body_src["error"]["message"]


def test_content_mismatch_code(client):
    resp = client.post(
        "/convert",
        data={"file": (BytesIO(b"fake"), "doc.pdf"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(resp, 400, "CONTENT_MISMATCH")


def test_zip_bomb_code(client):
    resp = client.post(
        "/convert",
        data={"file": (BytesIO(_make_zip_bomb()), "bomb.docx"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(resp, 400, "ZIP_BOMB")


def test_file_too_large_code(client):
    oversized = b"x" * (settings.max_file_size_bytes + 1)
    resp = client.post(
        "/convert",
        data={"file": (BytesIO(oversized), "big.txt"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(resp, 413, "FILE_TOO_LARGE")


def test_too_many_pages_code(client):
    pdf_bytes = _make_pdf(pages=settings.max_pdf_pages + 1)
    resp = client.post(
        "/convert",
        data={"file": (BytesIO(pdf_bytes), "long.pdf"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(resp, 400, "TOO_MANY_PAGES")


def test_pdf_password_required_and_invalid_codes(client, monkeypatch):
    encrypted = _make_pdf(pages=1, password="correct-password")
    resp = client.post(
        "/convert",
        data={"file": (BytesIO(encrypted), "locked.pdf"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    body = _assert_error_envelope(resp, 400, "PDF_PASSWORD_REQUIRED")
    assert "correct-password" not in body["error"]["message"]

    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(encrypted, "pdf", password="wrong-password")
    assert exc_info.value.code == "PDF_PASSWORD_INVALID"

    assert validate_file_content(encrypted, "pdf", password="correct-password") == "pdf"

    def _raise_invalid(*_args, **_kwargs):
        raise ValidationError(
            "The provided PDF password is invalid.",
            code="PDF_PASSWORD_INVALID",
        )

    monkeypatch.setattr(app_module, "convert_file", _raise_invalid)
    resp_invalid = client.post(
        "/convert",
        data={"file": (BytesIO(b"ok"), "note.txt"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(resp_invalid, 400, "PDF_PASSWORD_INVALID")


def test_timeout_busy_and_conversion_failed_never_leak_raw_exception(
    client, monkeypatch
):
    secret = "RAW_INTERNAL_SECRET_TRACE_987"

    def _raise_timeout(*_args, **_kwargs):
        raise ConversionTimeoutError(secret)

    monkeypatch.setattr(app_module, "convert_file", _raise_timeout)
    resp_timeout = client.post(
        "/convert",
        data={"file": (BytesIO(b"hello"), "note.txt"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    body_timeout = _assert_error_envelope(resp_timeout, 504, "TIMEOUT")
    assert secret not in body_timeout["error"]["message"]

    def _raise_busy(*_args, **_kwargs):
        raise ServiceBusyError(secret, retry_after=9)

    monkeypatch.setattr(app_module, "convert_file", _raise_busy)
    resp_busy = client.post(
        "/convert",
        data={"file": (BytesIO(b"hello"), "note.txt"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    body_busy = _assert_error_envelope(resp_busy, 503, "SERVICE_BUSY")
    assert resp_busy.headers.get("Retry-After") == "9"
    assert secret not in body_busy["error"]["message"]

    def _raise_crash(*_args, **_kwargs):
        raise RuntimeError(secret)

    monkeypatch.setattr(app_module, "convert_file", _raise_crash)
    resp_fail = client.post(
        "/convert",
        data={"file": (BytesIO(b"hello"), "note.txt"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    body_fail = _assert_error_envelope(resp_fail, 500, "CONVERSION_FAILED")
    assert secret not in body_fail["error"]["message"]


def test_rate_limited_code(client):
    for _ in range(20):
        ok = client.post(
            "/convert",
            data={"file": (BytesIO(b"hi"), "note.txt"), "target_format": "txt"},
            content_type="multipart/form-data",
        )
        assert ok.status_code == 200
    limited = client.post(
        "/convert",
        data={"file": (BytesIO(b"hi"), "note.txt"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    _assert_error_envelope(limited, 429, "RATE_LIMITED")
    assert int(limited.headers["Retry-After"]) >= 1


def test_not_found_and_method_not_allowed_use_error_envelope(client):
    _assert_error_envelope(client.get("/no-such-route"), 404, "NOT_FOUND")
    _assert_error_envelope(client.get("/convert"), 405, "METHOD_NOT_ALLOWED")


def test_internal_error_handler_hides_raw_exception():
    with app_module.app.app_context():
        resp, status = app_module.handle_unexpected_exception(
            RuntimeError("TOP_SECRET_DB_URI")
        )
    assert status == 500
    body = resp.get_json()
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert "TOP_SECRET_DB_URI" not in body["error"]["message"]
