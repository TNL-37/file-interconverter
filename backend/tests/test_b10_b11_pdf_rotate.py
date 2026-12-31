"""Unit and API tests for B10 PDF rotation and B11 clean duplicate-free pipeline."""

from __future__ import annotations

from io import BytesIO

from pypdf import PdfReader, PdfWriter
import pytest

import app as app_module
from converters import validate_pdf_rotation
from converters.pdf import rotate_pdf_pages
from validators import ValidationError


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_validate_pdf_rotation():
    assert validate_pdf_rotation(None) is None
    assert validate_pdf_rotation("   ") is None
    assert validate_pdf_rotation("90") == 90
    assert validate_pdf_rotation("180") == 180
    assert validate_pdf_rotation("270") == 270
    for bad in ("45", "360", "-90", "0", "cw"):
        with pytest.raises(ValidationError) as exc_info:
            validate_pdf_rotation(bad)
        assert exc_info.value.code == "VALIDATION_ERROR"


def test_rotate_pdf_pages_helper():
    raw = _make_pdf()
    rotated = rotate_pdf_pages(raw, 90)
    page = PdfReader(BytesIO(rotated)).pages[0]
    assert page.rotation == 90


def test_formats_exposes_pdf_rotate_flag(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    assert resp.get_json()["features"]["pdf_rotate"] is True


def test_convert_rotates_pdf_and_rejects_invalid_angle(client):
    raw = _make_pdf()
    r_ok = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw), "doc.pdf"),
            "target_format": "pdf",
            "rotate": "180",
        },
        content_type="multipart/form-data",
    )
    assert r_ok.status_code == 200
    assert PdfReader(BytesIO(r_ok.data)).pages[0].rotation == 180

    r_bad = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw), "doc.pdf"),
            "target_format": "pdf",
            "rotate": "45",
        },
        content_type="multipart/form-data",
    )
    assert r_bad.status_code == 400
    assert r_bad.get_json()["error"]["code"] == "VALIDATION_ERROR"
