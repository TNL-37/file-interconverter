"""Unit and API tests for B2 password-protected PDF unlocking and privacy."""

from __future__ import annotations

from io import BytesIO
import json
import logging
import zipfile

from pypdf import PdfReader, PdfWriter
import pytest
from reportlab.pdfgen import canvas

import app as app_module
from validators import ValidationError, decrypt_pdf_if_encrypted


def _make_pdf(texts: list[str], password: str | None = None) -> bytes:
    buf = BytesIO()
    c = canvas.Canvas(buf)
    for idx, line in enumerate(texts):
        if idx > 0:
            c.showPage()
        c.drawString(72, 720, line)
    c.save()
    raw = buf.getvalue()
    if password is None:
        return raw

    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(raw)))
    writer.encrypt(password, algorithm="RC4-128")
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def test_decrypt_pdf_if_encrypted_handles_plain_and_locked_pdfs():
    plain = _make_pdf(["Plain page"])
    assert decrypt_pdf_if_encrypted(plain) is plain

    locked = _make_pdf(["Locked page 1", "Locked page 2"], password="secret-key")
    with pytest.raises(ValidationError) as exc_req:
        decrypt_pdf_if_encrypted(locked)
    assert exc_req.value.code == "PDF_PASSWORD_REQUIRED"

    with pytest.raises(ValidationError) as exc_bad:
        decrypt_pdf_if_encrypted(locked, password="wrong-key")
    assert exc_bad.value.code == "PDF_PASSWORD_INVALID"

    with pytest.raises(ValidationError) as exc_long:
        decrypt_pdf_if_encrypted(locked, password="x" * 1025)
    assert exc_long.value.code == "PDF_PASSWORD_INVALID"

    unlocked = decrypt_pdf_if_encrypted(locked, password="secret-key")
    reader = PdfReader(BytesIO(unlocked))
    assert not reader.is_encrypted
    assert len(reader.pages) == 2
    assert "Locked page 1" in (reader.pages[0].extract_text() or "")
    assert "Locked page 2" in (reader.pages[1].extract_text() or "")


def test_convert_encrypted_pdf_across_targets_and_never_logs_password(client, caplog):
    secret = "TopSecretPass42"
    locked = _make_pdf(["Confidential Alpha", "Confidential Beta"], password=secret)

    with caplog.at_level(logging.INFO, logger="file-interconverter"):
        r_missing = client.post(
            "/convert",
            data={"file": (BytesIO(locked), "locked.pdf"), "target_format": "txt"},
            content_type="multipart/form-data",
        )
        assert r_missing.status_code == 400
        assert r_missing.get_json()["error"]["code"] == "PDF_PASSWORD_REQUIRED"

        r_wrong = client.post(
            "/convert",
            data={
                "file": (BytesIO(locked), "locked.pdf"),
                "target_format": "txt",
                "password": "WrongPassword99",
            },
            content_type="multipart/form-data",
        )
        assert r_wrong.status_code == 400
        assert r_wrong.get_json()["error"]["code"] == "PDF_PASSWORD_INVALID"
        assert "WrongPassword99" not in r_wrong.get_data(as_text=True)

        r_txt = client.post(
            "/convert",
            data={
                "file": (BytesIO(locked), "locked.pdf"),
                "target_format": "txt",
                "password": secret,
            },
            content_type="multipart/form-data",
        )
        assert r_txt.status_code == 200
        extracted = r_txt.get_data(as_text=True)
        assert "Confidential Alpha" in extracted
        assert "Confidential Beta" in extracted

        r_pdf = client.post(
            "/convert",
            data={
                "file": (BytesIO(locked), "locked.pdf"),
                "target_format": "pdf",
                "password": secret,
            },
            content_type="multipart/form-data",
        )
        assert r_pdf.status_code == 200
        out_reader = PdfReader(BytesIO(r_pdf.data))
        assert not out_reader.is_encrypted
        assert len(out_reader.pages) == 2

        r_png = client.post(
            "/convert",
            data={
                "file": (BytesIO(locked), "locked.pdf"),
                "target_format": "png",
                "password": secret,
            },
            content_type="multipart/form-data",
        )
        assert r_png.status_code == 200
        with zipfile.ZipFile(BytesIO(r_png.data)) as zf:
            assert len(zf.namelist()) == 2

        r_docx = client.post(
            "/convert",
            data={
                "file": (BytesIO(locked), "locked.pdf"),
                "target_format": "docx",
                "password": secret,
            },
            content_type="multipart/form-data",
        )
        assert r_docx.status_code == 200
        assert r_docx.data.startswith(b"PK\x03\x04")

    assert secret not in caplog.text
    assert "WrongPassword99" not in caplog.text


def test_batch_and_merge_with_encrypted_pdf(client):
    secret = "BatchMergePw!"
    locked = _make_pdf(["Protected Page 1", "Protected Page 2"], password=secret)

    # Batch without password records PDF_PASSWORD_REQUIRED in manifest while keeping valid file
    b_no_pw = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(b"Plain text note"), "note.txt"),
                (BytesIO(locked), "locked.pdf"),
            ],
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert b_no_pw.status_code == 200
    with zipfile.ZipFile(BytesIO(b_no_pw.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["succeeded"] == 1
        assert manifest["failed"] == 1
        codes = {item["error_code"] for item in manifest["items"] if item["error_code"]}
        assert codes == {"PDF_PASSWORD_REQUIRED"}

    # Batch with password converts both files
    b_ok = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(b"Plain text note"), "note.txt"),
                (BytesIO(locked), "locked.pdf"),
            ],
            "target_format": "pdf",
            "password": secret,
        },
        content_type="multipart/form-data",
    )
    assert b_ok.status_code == 200
    with zipfile.ZipFile(BytesIO(b_ok.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["succeeded"] == 2
        assert manifest["failed"] == 0

    # Merge without password rejects with PDF_PASSWORD_REQUIRED
    m_no_pw = client.post(
        "/merge",
        data={
            "files": [
                (BytesIO(locked), "locked.pdf"),
                (BytesIO(b"Trailing page"), "extra.txt"),
            ],
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert m_no_pw.status_code == 400
    assert m_no_pw.get_json()["error"]["code"] == "PDF_PASSWORD_REQUIRED"

    # Merge with password returns decrypted 3-page PDF
    m_ok = client.post(
        "/merge",
        data={
            "files": [
                (BytesIO(locked), "locked.pdf"),
                (BytesIO(b"Trailing page"), "extra.txt"),
            ],
            "target_format": "pdf",
            "password": secret,
        },
        content_type="multipart/form-data",
    )
    assert m_ok.status_code == 200
    merged_reader = PdfReader(BytesIO(m_ok.data))
    assert not merged_reader.is_encrypted
    assert len(merged_reader.pages) == 3
