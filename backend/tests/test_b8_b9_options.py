"""Unit and API tests for B8 PDF metadata stripping and B9 image max_dim resize."""

from __future__ import annotations

from io import BytesIO

from PIL import Image
from pypdf import PdfReader, PdfWriter
import pytest

import app as app_module
from converters import validate_max_dim
from converters.pdf import strip_pdf_metadata
from validators import ValidationError


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_pdf_with_metadata() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata(
        {"/Author": "Secret Author", "/Title": "Confidential", "/Creator": "TestSuite"}
    )
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_png(width: int = 800, height: int = 400) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(buf, format="PNG")
    return buf.getvalue()


def test_validate_max_dim():
    assert validate_max_dim(None) is None
    assert validate_max_dim("  ") is None
    assert validate_max_dim("100") == 100
    assert validate_max_dim("1024") == 1024
    assert validate_max_dim("4096") == 4096
    for bad in ("50", "5000", "abc", "-100", "1024.5"):
        with pytest.raises(ValidationError) as exc_info:
            validate_max_dim(bad)
        assert exc_info.value.code == "VALIDATION_ERROR"


def test_strip_pdf_metadata_helper():
    raw = _make_pdf_with_metadata()
    assert PdfReader(BytesIO(raw)).metadata.get("/Author") == "Secret Author"
    cleaned = strip_pdf_metadata(raw)
    meta = PdfReader(BytesIO(cleaned)).metadata
    assert meta is None or meta.get("/Author") is None


def test_formats_exposes_b8_b9_flags(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["image_max_dim"] == {"min": 100, "max": 4096}
    assert body["features"]["strip_metadata"] is True
    assert body["features"]["image_resize"] is True


def test_convert_strip_metadata_and_max_dim(client):
    pdf_raw = _make_pdf_with_metadata()
    r_pdf = client.post(
        "/convert",
        data={
            "file": (BytesIO(pdf_raw), "secret.pdf"),
            "target_format": "pdf",
            "strip_metadata": "true",
        },
        content_type="multipart/form-data",
    )
    assert r_pdf.status_code == 200
    meta = PdfReader(BytesIO(r_pdf.data)).metadata
    assert meta is None or meta.get("/Author") is None

    png_raw = _make_png(800, 400)
    r_img = client.post(
        "/convert",
        data={
            "file": (BytesIO(png_raw), "wide.png"),
            "target_format": "jpeg",
            "max_dim": "400",
        },
        content_type="multipart/form-data",
    )
    assert r_img.status_code == 200
    with Image.open(BytesIO(r_img.data)) as out:
        assert out.size == (400, 200)

    r_bad = client.post(
        "/convert",
        data={
            "file": (BytesIO(png_raw), "wide.png"),
            "target_format": "jpeg",
            "max_dim": "10",
        },
        content_type="multipart/form-data",
    )
    assert r_bad.status_code == 400
    assert r_bad.get_json()["error"]["code"] == "VALIDATION_ERROR"
