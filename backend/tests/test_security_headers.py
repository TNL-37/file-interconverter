"""Unit tests for A14 security headers, CORS exposure, vercel.json CSP, and temp cleanup."""

from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
import subprocess
import tempfile

from PIL import Image
import pytest

import app as app_module
from converters import office as office_module
from converters import pdf as pdf_module

REPO_ROOT = Path(__file__).resolve().parents[2]
ALLOWED_ORIGIN = "https://file-interconverter.vercel.app"
EXPECTED_EXPOSED_HEADERS = {
    "content-disposition",
    "x-request-id",
    "retry-after",
    "x-ratelimit-limit",
    "x-ratelimit-remaining",
    "x-ratelimit-reset",
}


def _make_png_bytes() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (12, 12), (40, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _assert_api_security_headers(headers, *, expect_hsts: bool = False) -> None:
    assert headers.get("X-Content-Type-Options") == "nosniff"
    assert headers.get("X-Frame-Options") == "DENY"
    assert headers.get("Referrer-Policy") == "no-referrer"
    assert (
        headers.get("Permissions-Policy") == "camera=(), microphone=(), geolocation=()"
    )
    assert headers.get("Cross-Origin-Opener-Policy") == "same-origin"
    assert headers.get("Cross-Origin-Resource-Policy") == "cross-origin"
    assert (
        headers.get("Content-Security-Policy")
        == "default-src 'none'; frame-ancestors 'none'"
    )
    assert headers.get("Cache-Control") == "no-store"
    assert headers.get("X-Request-ID")
    if expect_hsts:
        assert (
            headers.get("Strict-Transport-Security")
            == "max-age=31536000; includeSubDomains"
        )
    else:
        assert "Strict-Transport-Security" not in headers


@pytest.fixture
def client():
    app_module.app.config["TESTING"] = True
    with app_module.app.test_client() as test_client:
        yield test_client


def test_security_headers_on_success_and_error_responses(client):
    health = client.get("/health")
    assert health.status_code == 200
    _assert_api_security_headers(health.headers)

    formats = client.get("/formats")
    assert formats.status_code == 200
    _assert_api_security_headers(formats.headers)

    converted = client.post(
        "/convert",
        data={
            "file": (BytesIO(b"hello headers"), "note.txt"),
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert converted.status_code == 200
    _assert_api_security_headers(converted.headers)

    bad_req = client.post("/convert", data={})
    assert bad_req.status_code == 400
    _assert_api_security_headers(bad_req.headers)

    not_found = client.get("/does-not-exist")
    assert not_found.status_code == 404
    _assert_api_security_headers(not_found.headers)

    method_not_allowed = client.delete("/health")
    assert method_not_allowed.status_code == 405
    _assert_api_security_headers(method_not_allowed.headers)


def test_hsts_header_sent_only_on_https_requests(client):
    https_resp = client.get(
        "/health",
        environ_overrides={"wsgi.url_scheme": "https"},
    )
    assert https_resp.status_code == 200
    _assert_api_security_headers(https_resp.headers, expect_hsts=True)


def test_cors_exposes_required_headers_and_blocks_disallowed_origin(client):
    preflight = client.options(
        "/convert",
        headers={
            "Origin": ALLOWED_ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "X-Request-ID",
        },
    )
    assert preflight.headers.get("Access-Control-Allow-Origin") == ALLOWED_ORIGIN
    allow_headers = {
        h.strip().lower()
        for h in preflight.headers.get("Access-Control-Allow-Headers", "").split(",")
        if h.strip()
    }
    assert "x-request-id" in allow_headers
    allow_methods = {
        m.strip().upper()
        for m in preflight.headers.get("Access-Control-Allow-Methods", "").split(",")
        if m.strip()
    }
    assert "POST" in allow_methods

    actual = client.post(
        "/convert",
        headers={"Origin": ALLOWED_ORIGIN},
        data={
            "file": (BytesIO(b"cors test"), "sample.txt"),
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert actual.status_code == 200
    assert actual.headers.get("Access-Control-Allow-Origin") == ALLOWED_ORIGIN
    exposed = {
        h.strip().lower()
        for h in actual.headers.get("Access-Control-Expose-Headers", "").split(",")
        if h.strip()
    }
    assert EXPECTED_EXPOSED_HEADERS.issubset(exposed)

    denied = client.get("/formats", headers={"Origin": "https://evil.example"})
    assert denied.status_code == 200
    assert "Access-Control-Allow-Origin" not in denied.headers


def test_vercel_json_defines_strict_csp_and_no_inline_styles_or_scripts():
    vercel_path = REPO_ROOT / "frontend" / "vercel.json"
    data = json.loads(vercel_path.read_text(encoding="utf-8"))
    rules = data["headers"]
    assert rules and rules[0]["source"] == "/(.*)"
    headers = {item["key"]: item["value"] for item in rules[0]["headers"]}

    csp = headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "style-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "'unsafe-inline'" not in csp
    assert "'unsafe-eval'" not in csp
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["X-Frame-Options"] == "DENY"
    assert headers["Referrer-Policy"] == "no-referrer"
    assert headers["Permissions-Policy"] == "camera=(), microphone=(), geolocation=()"
    assert "max-age=31536000" in headers["Strict-Transport-Security"]

    html = (REPO_ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert not re.search(r"\bstyle\s*=", html, flags=re.IGNORECASE)
    for match in re.finditer(
        r"<script\b[^>]*>(.*?)</script>", html, flags=re.IGNORECASE | re.DOTALL
    ):
        assert match.group(1).strip() == ""


def test_endpoints_leave_no_temp_files_behind(client, tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    png = _make_png_bytes()

    r1 = client.post(
        "/convert",
        data={"file": (BytesIO(b"temp leak check"), "a.txt"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    assert r1.status_code == 200

    r2 = client.post(
        "/convert",
        data={"file": (BytesIO(png), "pic.png"), "target_format": "docx"},
        content_type="multipart/form-data",
    )
    assert r2.status_code == 200

    r3 = client.post(
        "/convert",
        data={"file": (BytesIO(b"not a pdf"), "fake.pdf"), "target_format": "txt"},
        content_type="multipart/form-data",
    )
    assert r3.status_code == 400

    r4 = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(b"ok item"), "ok.txt"),
                (BytesIO(b"bad"), "broken.pdf"),
            ],
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert r4.status_code == 200

    r5 = client.post(
        "/merge",
        data={
            "files": [
                (BytesIO(b"first"), "one.txt"),
                (BytesIO(b"second"), "two.txt"),
            ],
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert r5.status_code == 200

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("outcome", ["success", "nonzero", "timeout"])
def test_libreoffice_tempdir_cleaned_on_all_outcomes(tmp_path, monkeypatch, outcome):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    class FakePopen:
        def __init__(self, cmd, **_kwargs):
            self.cmd = cmd
            self.pid = 99999
            self.returncode = 0 if outcome == "success" else 1
            self.stdout = None
            self.stderr = None
            self._calls = 0

        def poll(self):
            return (
                None if self._calls == 0 and outcome == "timeout" else self.returncode
            )

        def communicate(self, timeout=None):
            self._calls += 1
            if outcome == "timeout" and self._calls == 1:
                raise subprocess.TimeoutExpired(self.cmd, timeout=timeout or 1)
            if outcome == "success":
                outdir = self.cmd[self.cmd.index("--outdir") + 1]
                (Path(outdir) / "input.pdf").write_bytes(b"%PDF-1.4\n%%EOF")
            return ("", "")

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(office_module.subprocess, "Popen", FakePopen)

    if outcome == "success":
        buf = office_module.convert_with_libreoffice(b"docx-bytes", "docx", "pdf")
        assert buf.getvalue().startswith(b"%PDF-")
    elif outcome == "nonzero":
        with pytest.raises(RuntimeError):
            office_module.convert_with_libreoffice(b"docx-bytes", "docx", "pdf")
    else:
        with pytest.raises(office_module.ConversionTimeoutError):
            office_module.convert_with_libreoffice(b"docx-bytes", "docx", "pdf")

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("should_fail", [False, True])
def test_pdf_to_docx_tempdir_cleaned_on_success_and_fallback(
    tmp_path, monkeypatch, should_fail
):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    sample_pdf, _, _ = app_module.convert_file(b"cleanup check", "txt", "pdf", "doc")

    class FakeConverter:
        def __init__(self, _pdf_path):
            pass

        def convert(self, docx_path):
            if should_fail:
                raise RuntimeError("boom")
            Path(docx_path).write_bytes(b"PK\x03\x04fake-docx")

        def close(self):
            pass

    monkeypatch.setattr(pdf_module, "Pdf2DocxConverter", FakeConverter)
    out = pdf_module.pdf_to_docx(sample_pdf)
    assert out.startswith(b"PK\x03\x04")
    assert list(tmp_path.iterdir()) == []
