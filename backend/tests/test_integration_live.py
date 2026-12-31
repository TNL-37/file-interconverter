"""Integration tests executed against a live containerized API (LibreOffice + OCR)."""

from __future__ import annotations

from io import BytesIO
import json
import os
import urllib.error
import urllib.request
import uuid
import zipfile

from docx import Document
from PIL import Image, ImageDraw, ImageFont
from pypdf import PdfReader, PdfWriter
import pytest
from reportlab.pdfgen import canvas

pytestmark = pytest.mark.integration

LIVE_API_URL = os.environ.get("API_BASE_URL", "").strip().rstrip("/")
REQUIRE_LIVE_API = os.environ.get("REQUIRE_INTEGRATION", "").strip() == "1"


def _require_live_url() -> str:
    if not LIVE_API_URL:
        if REQUIRE_LIVE_API:
            pytest.fail("REQUIRE_INTEGRATION=1 requires API_BASE_URL to be set")
        pytest.skip("API_BASE_URL is not set; skipping live container integration test")
    return LIVE_API_URL


def _encode_multipart(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, bytes]],
) -> tuple[bytes, str]:
    boundary = f"----fi-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )
    for field_name, filename, content in files:
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f"Content-Type: application/octet-stream\r\n\r\n"
            ).encode("utf-8")
            + content
            + b"\r\n"
        )
    chunks.append(f"--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _request(
    method: str,
    url: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            return resp.status, resp_headers, resp.read()
    except urllib.error.HTTPError as err:
        err_headers = {k.lower(): v for k, v in err.headers.items()}
        return err.code, err_headers, err.read()


def _make_ocr_png(text: str = "HELLO OCR") -> bytes:
    img = Image.new("RGB", (600, 160), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.load_default(size=42)
    except TypeError:
        font = ImageFont.load_default()
    draw.text((30, 50), text, fill=(0, 0, 0), font=font)
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_docx(text: str) -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_live_health_and_formats():
    base_url = _require_live_url()
    status, headers, raw = _request("GET", f"{base_url}/health")
    assert status == 200
    assert json.loads(raw.decode("utf-8")) == {"status": "ok"}
    assert headers.get("x-request-id")

    f_status, _, f_raw = _request("GET", f"{base_url}/formats")
    assert f_status == 200
    payload = json.loads(f_raw.decode("utf-8"))
    assert len(payload["matrix"]) == 36
    assert [m["id"] for m in payload["modes"]] == [
        "standard",
        "ocr",
        "high_quality",
        "fast",
    ]
    assert set(payload["merge_warnings"]) == {"txt", "docx", "pptx"}


def test_live_ocr_extracts_text():
    base_url = _require_live_url()
    body, content_type = _encode_multipart(
        [("target_format", "txt")],
        [("file", "scan.png", _make_ocr_png("HELLO OCR"))],
    )
    status, _, raw = _request(
        "POST",
        f"{base_url}/convert",
        body=body,
        headers={"Content-Type": content_type},
    )
    assert status == 200
    extracted = raw.decode("utf-8").upper()
    assert "HELLO" in extracted


def test_live_batch_manifest_and_merge_with_libreoffice():
    base_url = _require_live_url()
    docx_bytes = _make_docx("Docker Batch Document")

    batch_body, batch_ct = _encode_multipart(
        [("target_format", "pdf")],
        [
            ("files", "valid.docx", docx_bytes),
            ("files", "broken.pdf", b"not a real pdf"),
        ],
    )
    b_status, _, b_raw = _request(
        "POST",
        f"{base_url}/convert-batch",
        body=batch_body,
        headers={"Content-Type": batch_ct},
    )
    assert b_status == 200
    with zipfile.ZipFile(BytesIO(b_raw)) as zf:
        assert sorted(zf.namelist()) == ["manifest.json", "valid.pdf"]
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["succeeded"] == 1
        assert manifest["failed"] == 1
        pdf_text = "\n".join(
            page.extract_text() or ""
            for page in PdfReader(BytesIO(zf.read("valid.pdf"))).pages
        )
        assert "Docker Batch" in pdf_text

    merge_body, merge_ct = _encode_multipart(
        [("target_format", "pdf")],
        [
            ("files", "part1.docx", docx_bytes),
            ("files", "part2.txt", b"Second merged page"),
        ],
    )
    m_status, _, m_raw = _request(
        "POST",
        f"{base_url}/merge",
        body=merge_body,
        headers={"Content-Type": merge_ct},
    )
    assert m_status == 200
    assert len(PdfReader(BytesIO(m_raw)).pages) == 2


def test_live_error_envelope_and_request_id():
    base_url = _require_live_url()
    body, content_type = _encode_multipart(
        [("target_format", "txt")],
        [("file", "bad.pdf", b"not a real pdf")],
    )
    status, headers, raw = _request(
        "POST",
        f"{base_url}/convert",
        body=body,
        headers={"Content-Type": content_type, "X-Request-ID": "ci-int-test-1"},
    )
    assert status == 400
    assert headers.get("x-request-id") == "ci-int-test-1"
    payload = json.loads(raw.decode("utf-8"))
    assert payload["error"]["code"] == "CONTENT_MISMATCH"
    assert payload["error"]["message"]


def _make_encrypted_pdf(text: str, password: str) -> bytes:
    buf = BytesIO()
    c = canvas.Canvas(buf)
    c.drawString(72, 720, text)
    c.save()
    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(buf.getvalue())))
    writer.encrypt(password, algorithm="RC4-128")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_live_mode_and_pdf_password():
    base_url = _require_live_url()
    pdf_buf = BytesIO()
    c = canvas.Canvas(pdf_buf)
    c.drawString(72, 720, "Live Mode Check")
    c.save()
    plain_pdf = pdf_buf.getvalue()

    bad_body, bad_ct = _encode_multipart(
        [("target_format", "png"), ("mode", "invalid_mode")],
        [("file", "mode.pdf", plain_pdf)],
    )
    bad_status, _, bad_raw = _request(
        "POST",
        f"{base_url}/convert",
        body=bad_body,
        headers={"Content-Type": bad_ct},
    )
    assert bad_status == 400
    assert json.loads(bad_raw.decode("utf-8"))["error"]["code"] == "VALIDATION_ERROR"

    fast_body, fast_ct = _encode_multipart(
        [("target_format", "png"), ("mode", "fast")],
        [("file", "mode.pdf", plain_pdf)],
    )
    fast_status, _, fast_raw = _request(
        "POST",
        f"{base_url}/convert",
        body=fast_body,
        headers={"Content-Type": fast_ct},
    )
    assert fast_status == 200
    assert fast_raw.startswith(bytes.fromhex("89504e470d0a1a0a"))

    secret = "DockerSecret42"
    locked_pdf = _make_encrypted_pdf("Unlocked In Docker", secret)

    no_pw_body, no_pw_ct = _encode_multipart(
        [("target_format", "txt")],
        [("file", "locked.pdf", locked_pdf)],
    )
    no_pw_status, _, no_pw_raw = _request(
        "POST",
        f"{base_url}/convert",
        body=no_pw_body,
        headers={"Content-Type": no_pw_ct},
    )
    assert no_pw_status == 400
    assert (
        json.loads(no_pw_raw.decode("utf-8"))["error"]["code"]
        == "PDF_PASSWORD_REQUIRED"
    )

    wrong_body, wrong_ct = _encode_multipart(
        [("target_format", "txt"), ("password", "WrongPass99")],
        [("file", "locked.pdf", locked_pdf)],
    )
    wrong_status, _, wrong_raw = _request(
        "POST",
        f"{base_url}/convert",
        body=wrong_body,
        headers={"Content-Type": wrong_ct},
    )
    assert wrong_status == 400
    assert (
        json.loads(wrong_raw.decode("utf-8"))["error"]["code"] == "PDF_PASSWORD_INVALID"
    )

    ok_body, ok_ct = _encode_multipart(
        [("target_format", "txt"), ("password", secret)],
        [("file", "locked.pdf", locked_pdf)],
    )
    ok_status, _, ok_raw = _request(
        "POST",
        f"{base_url}/convert",
        body=ok_body,
        headers={"Content-Type": ok_ct},
    )
    assert ok_status == 200
    assert "Unlocked In Docker" in ok_raw.decode("utf-8")
