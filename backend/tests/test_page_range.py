"""Unit and API tests for B3 PDF page_range validation and slicing."""

from __future__ import annotations

from io import BytesIO
import zipfile

from pypdf import PdfReader, PdfWriter
import pytest
from reportlab.pdfgen import canvas

import app as app_module
from converters import parse_page_range, select_pdf_pages, validate_page_range_syntax
from validators import ValidationError


def _make_pdf(pages: list[str], password: str | None = None) -> bytes:
    buf = BytesIO()
    c = canvas.Canvas(buf)
    for idx, label in enumerate(pages):
        if idx > 0:
            c.showPage()
        c.drawString(72, 720, label)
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


def test_parse_page_range_valid_cases():
    assert validate_page_range_syntax(None) is None
    assert validate_page_range_syntax("   ") is None
    assert parse_page_range(None, 5) is None
    assert parse_page_range("1", 5) == [0]
    assert parse_page_range("1-3, 5", 5) == [0, 1, 2, 4]
    assert parse_page_range("5, 2-3, 2", 5) == [4, 1, 2]
    assert parse_page_range(" 1 - 2 ", 3) == [0, 1]


@pytest.mark.parametrize(
    "bad_spec",
    [
        "0",
        "0-2",
        "-1",
        "1-",
        "3-1",
        "abc",
        "1,,2",
        "1-2-3",
        "6",
        "2-7",
        "1," * 51 + "2",
        "1-" + "9" * 130,
    ],
)
def test_parse_page_range_rejects_invalid_specs(bad_spec):
    with pytest.raises(ValidationError) as exc_info:
        parse_page_range(bad_spec, 5)
    assert exc_info.value.code == "VALIDATION_ERROR"


def test_select_pdf_pages_preserves_requested_order():
    raw = _make_pdf(["Page One", "Page Two", "Page Three", "Page Four"])
    assert select_pdf_pages(raw, None) is raw

    sliced = select_pdf_pages(raw, "4, 1-2")
    reader = PdfReader(BytesIO(sliced))
    texts = [(p.extract_text() or "").strip() for p in reader.pages]
    assert texts == ["Page Four", "Page One", "Page Two"]


def test_api_convert_page_range_pdf_txt_png_and_password(client):
    raw = _make_pdf(["Alpha", "Beta", "Gamma", "Delta"])
    r_pdf = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw), "book.pdf"),
            "target_format": "pdf",
            "page_range": "2, 4",
        },
        content_type="multipart/form-data",
    )
    assert r_pdf.status_code == 200
    out_reader = PdfReader(BytesIO(r_pdf.data))
    assert len(out_reader.pages) == 2
    assert "Beta" in (out_reader.pages[0].extract_text() or "")
    assert "Delta" in (out_reader.pages[1].extract_text() or "")

    r_txt = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw), "book.pdf"),
            "target_format": "txt",
            "page_range": "3",
        },
        content_type="multipart/form-data",
    )
    assert r_txt.status_code == 200
    body = r_txt.get_data(as_text=True)
    assert "Gamma" in body
    assert "Alpha" not in body

    r_png = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw), "book.pdf"),
            "target_format": "png",
            "page_range": "1-2",
        },
        content_type="multipart/form-data",
    )
    assert r_png.status_code == 200
    with zipfile.ZipFile(BytesIO(r_png.data)) as zf:
        assert len(zf.namelist()) == 2

    locked = _make_pdf(["Sec1", "Sec2", "Sec3"], password="pw123")
    r_locked = client.post(
        "/convert",
        data={
            "file": (BytesIO(locked), "secret.pdf"),
            "target_format": "txt",
            "password": "pw123",
            "page_range": "2",
        },
        content_type="multipart/form-data",
    )
    assert r_locked.status_code == 200
    locked_txt = r_locked.get_data(as_text=True)
    assert "Sec2" in locked_txt
    assert "Sec1" not in locked_txt


def test_api_rejects_page_range_on_non_pdf_batch_merge_and_oob(client):
    r_txt = client.post(
        "/convert",
        data={
            "file": (BytesIO(b"plain"), "a.txt"),
            "target_format": "pdf",
            "page_range": "1",
        },
        content_type="multipart/form-data",
    )
    assert r_txt.status_code == 400
    assert r_txt.get_json()["error"]["code"] == "VALIDATION_ERROR"

    raw = _make_pdf(["One", "Two"])
    r_oob = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw), "a.pdf"),
            "target_format": "pdf",
            "page_range": "1-5",
        },
        content_type="multipart/form-data",
    )
    assert r_oob.status_code == 400
    assert r_oob.get_json()["error"]["code"] == "VALIDATION_ERROR"

    r_batch = client.post(
        "/convert-batch",
        data={
            "files": [(BytesIO(raw), "a.pdf")],
            "target_format": "txt",
            "page_range": "1",
        },
        content_type="multipart/form-data",
    )
    assert r_batch.status_code == 400
    assert r_batch.get_json()["error"]["code"] == "VALIDATION_ERROR"

    r_merge = client.post(
        "/merge",
        data={
            "files": [(BytesIO(raw), "a.pdf"), (BytesIO(b"tail"), "b.txt")],
            "target_format": "pdf",
            "page_range": "1",
        },
        content_type="multipart/form-data",
    )
    assert r_merge.status_code == 400
    assert r_merge.get_json()["error"]["code"] == "VALIDATION_ERROR"


def test_formats_exposes_page_range_feature_flag(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    assert resp.get_json()["features"]["page_range"] is True
