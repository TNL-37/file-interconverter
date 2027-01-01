"""Regression tests for Phase 2 critical bug fixes."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import json
import zipfile

from PIL import Image
from pypdf import PdfReader
import pytest

import app as app_module
from converters import (
    ConversionTimeoutError,
    conversion_deadline,
    conversion_warnings_context,
    convert_file,
    options as options_module,
)
from converters import image as image_module
from converters import office as office_module
from converters import pdf as pdf_module
from converters import text as text_module
from utilities.filenames import (
    MAX_STEM_LENGTH,
    RESERVED_ZIP_NAMES,
    unique_filename,
)
from validators import ValidationError

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client
    app_module.limiter.reset()


def _make_sample_pdf(text: str = "Phase 2 sample") -> bytes:
    data, _, _ = convert_file(text.encode("utf-8"), "txt", "pdf", "doc")
    return data


def _make_dpi_icc_png() -> tuple[bytes, bytes, tuple[float, float]]:
    img = Image.new("RGB", (64, 48), (40, 120, 200))
    fake_icc = b"FAKE_ICC_PROFILE_BYTES_FOR_ROUNDTRIP"
    dpi = (150.0, 150.0)
    buf = BytesIO()
    img.save(buf, format="PNG", dpi=dpi, icc_profile=fake_icc)
    return buf.getvalue(), fake_icc, dpi


def test_unique_filename_handles_collisions_case_unicode_multidot_reserved_and_len():
    used: set[str] = {name.casefold() for name in RESERVED_ZIP_NAMES}
    r1 = unique_filename("report.pdf", used)
    r2 = unique_filename("report_2.pdf", used)
    r3 = unique_filename("report_3.pdf", used)
    r4 = unique_filename("report.pdf", used)
    r5 = unique_filename("REPORT.PDF", used)
    assert [r1, r2, r3, r4, r5] == [
        "report.pdf",
        "report_2.pdf",
        "report_3.pdf",
        "report_4.pdf",
        "REPORT_5.pdf",
    ]

    m1 = unique_filename("manifest.json", used)
    m2 = unique_filename("MANIFEST.JSON", used)
    assert m1.casefold() != "manifest.json"
    assert m2.casefold() != "manifest.json"
    assert m1.casefold() != m2.casefold()

    u1 = unique_filename("रिपोर्ट.pdf", used)
    u2 = unique_filename("रिपोर्ट.pdf", used)
    assert u1 == "रिपोर्ट.pdf"
    assert u2 == "रिपोर्ट_2.pdf"

    md1 = unique_filename("archive.v1.2.pdf", used)
    md2 = unique_filename("archive..v1.2.pdf", used)
    assert md1 == "archive.v1.2.pdf"
    assert ".." not in md2

    long_stem = "x" * 130
    l1 = unique_filename(f"{long_stem}.pdf", used)
    l2 = unique_filename(f"{long_stem}.pdf", used)
    assert len(l1.rsplit(".", 1)[0]) <= MAX_STEM_LENGTH
    assert len(l2.rsplit(".", 1)[0]) <= MAX_STEM_LENGTH
    assert l1.casefold() != l2.casefold()
    assert l1.endswith(".pdf") and l2.endswith(".pdf")


def test_batch_duplicate_filenames_and_reserved_manifest_never_collide(client):
    resp = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(b"one"), "report.txt"),
                (BytesIO(b"two"), "report_2.txt"),
                (BytesIO(b"three"), "Report.txt"),
                (BytesIO(b"four"), "report.txt"),
                (BytesIO(b"five"), "MANIFEST.txt"),
            ],
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    with zipfile.ZipFile(BytesIO(resp.data)) as zf:
        names = zf.namelist()
        assert len(names) == len({n.casefold() for n in names})
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["succeeded"] == 5
        assert manifest["failed"] == 0
        out_files = [item["output_file"] for item in manifest["items"]]
        assert len(out_files) == len({f.casefold() for f in out_files})
        for f in out_files:
            assert f in names


def test_iter_pdf_pages_closes_handles_and_enforces_pixel_budget(monkeypatch):
    pdf_bytes = _make_sample_pdf("Budget check")
    closed: list[str] = []

    class FakeBitmap:
        def to_pil(self):
            return Image.new("RGB", (50, 50), (255, 255, 255))

        def close(self):
            closed.append("bitmap")

    class FakePage:
        def get_size(self):
            return (100, 100)

        def render(self, scale=1.0):
            return FakeBitmap()

        def close(self):
            closed.append("page")

    class FakeDoc:
        def __init__(self, _b):
            self.pages = [FakePage(), FakePage()]

        def __len__(self):
            return len(self.pages)

        def __getitem__(self, idx):
            return self.pages[idx]

        def close(self):
            closed.append("doc")

    monkeypatch.setattr(pdf_module.pdfium, "PdfDocument", FakeDoc)
    monkeypatch.setattr(
        pdf_module,
        "settings",
        replace(pdf_module.settings, max_rendered_pixels=50000),
    )
    gen = pdf_module.iter_pdf_pages(pdf_bytes, scale=1.0)
    first = next(gen)
    assert first.size == (50, 50)
    first.close()
    assert closed.count("bitmap") == 1 and closed.count("page") == 1
    second = next(gen)
    second.close()
    with pytest.raises(StopIteration):
        next(gen)
    assert closed.count("doc") == 1

    # Reject when aggregate pixel estimate exceeds budget before rendering
    monkeypatch.setattr(
        pdf_module,
        "settings",
        replace(pdf_module.settings, max_rendered_pixels=12000),
    )
    with pytest.raises(ValidationError) as exc_info:
        list(pdf_module.iter_pdf_pages(pdf_bytes, scale=1.0))
    assert "budget" in str(exc_info.value).lower()


def test_pdf_to_docx_always_closes_converter_and_handles_timeout(monkeypatch):
    pdf_bytes = _make_sample_pdf("Close check")
    events: list[str] = []

    class ClosingConverter:
        def __init__(self, _path):
            events.append("init")

        def convert(self, _docx_path):
            events.append("convert")
            raise RuntimeError("pdf2docx failed")

        def close(self):
            events.append("close")

    monkeypatch.setattr(pdf_module, "Pdf2DocxConverter", ClosingConverter)
    with conversion_warnings_context() as warns:
        out = pdf_module.pdf_to_docx(pdf_bytes, mode="auto")
    assert out.startswith(b"PK\x03\x04")
    assert events == ["init", "convert", "close"]
    assert len(warns) == 1
    assert warns[0]["code"] == "PDF_DOCX_IMAGE_FALLBACK"
    assert warns[0]["editable"] is False
    assert warns[0]["fallback_used"] is True

    # ConversionTimeoutError must NOT fall back to image rendering
    class TimeoutConverter:
        def __init__(self, _path):
            pass

        def convert(self, _docx_path):
            raise ConversionTimeoutError("deadline hit")

        def close(self):
            events.append("timeout_close")

    monkeypatch.setattr(pdf_module, "Pdf2DocxConverter", TimeoutConverter)
    with pytest.raises(ConversionTimeoutError):
        pdf_module.pdf_to_docx(pdf_bytes, mode="auto")
    assert "timeout_close" in events

    # Expired deadline fails immediately
    with conversion_deadline(0.0):
        with pytest.raises(ConversionTimeoutError):
            pdf_module.pdf_to_docx(pdf_bytes, mode="auto")


def test_pdf_to_docx_modes_and_warning_headers(client, monkeypatch):
    pdf_bytes = _make_sample_pdf("Editable mode text")

    def _boom(_path):
        raise RuntimeError("structured failed")

    monkeypatch.setattr(pdf_module, "Pdf2DocxConverter", _boom)

    # auto -> image fallback warning headers
    r_auto = client.post(
        "/convert",
        data={
            "file": (BytesIO(pdf_bytes), "sample.pdf"),
            "target_format": "docx",
            "mode": "auto",
        },
        content_type="multipart/form-data",
    )
    assert r_auto.status_code == 200
    assert r_auto.headers.get("X-Conversion-Fallback") == "true"
    assert r_auto.headers.get("X-Conversion-Editable") == "false"
    w_auto = json.loads(r_auto.headers["X-Conversion-Warnings"])
    assert w_auto[0]["code"] == "PDF_DOCX_IMAGE_FALLBACK"

    # editable -> text fallback, never image-only
    r_edit = client.post(
        "/convert",
        data={
            "file": (BytesIO(pdf_bytes), "sample.pdf"),
            "target_format": "docx",
            "mode": "editable",
        },
        content_type="multipart/form-data",
    )
    assert r_edit.status_code == 200
    assert r_edit.headers.get("X-Conversion-Fallback") == "true"
    assert r_edit.headers.get("X-Conversion-Editable") == "true"
    w_edit = json.loads(r_edit.headers["X-Conversion-Warnings"])
    assert w_edit[0]["code"] == "PDF_DOCX_TEXT_FALLBACK"

    # layout -> image-only DOCX without fallback
    r_layout = client.post(
        "/convert",
        data={
            "file": (BytesIO(pdf_bytes), "sample.pdf"),
            "target_format": "docx",
            "mode": "layout",
        },
        content_type="multipart/form-data",
    )
    assert r_layout.status_code == 200
    assert r_layout.headers.get("X-Conversion-Editable") == "false"
    assert "X-Conversion-Fallback" not in r_layout.headers
    w_layout = json.loads(r_layout.headers["X-Conversion-Warnings"])
    assert w_layout[0]["code"] == "PDF_DOCX_IMAGE_ONLY"

    # ocr -> editable OCR DOCX
    monkeypatch.setattr(
        text_module.pytesseract, "image_to_string", lambda _i, lang="eng": "OCR DOC"
    )
    r_ocr = client.post(
        "/convert",
        data={
            "file": (BytesIO(pdf_bytes), "sample.pdf"),
            "target_format": "docx",
            "mode": "ocr",
        },
        content_type="multipart/form-data",
    )
    assert r_ocr.status_code == 200
    assert r_ocr.headers.get("X-Conversion-Editable") == "true"
    w_ocr = json.loads(r_ocr.headers["X-Conversion-Warnings"])
    assert any(w["code"] == "PDF_DOCX_OCR_TEXT" for w in w_ocr)

    # Batch manifest records warnings and warning_count
    r_batch = client.post(
        "/convert-batch",
        data={
            "files": [(BytesIO(pdf_bytes), "sample.pdf")],
            "target_format": "docx",
            "mode": "auto",
        },
        content_type="multipart/form-data",
    )
    assert r_batch.status_code == 200
    with zipfile.ZipFile(BytesIO(r_batch.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["warning_count"] >= 1
        assert manifest["items"][0]["warnings"][0]["code"] == "PDF_DOCX_IMAGE_FALLBACK"


def test_image_icc_and_dpi_preserved_and_cmyk_office_safe():
    png_bytes, fake_icc, dpi = _make_dpi_icc_png()
    with options_module.image_max_dim(None):
        jpeg_bytes, _, _ = image_module.convert_image_bytes(png_bytes, "pic", "jpeg")
    with Image.open(BytesIO(jpeg_bytes)) as out_im:
        assert out_im.info.get("icc_profile") == fake_icc
        out_dpi = out_im.info.get("dpi")
        assert out_dpi is not None and abs(out_dpi[0] - dpi[0]) < 1.0

    # CMYK image embeds cleanly into DOCX and PPTX
    cmyk_img = Image.new("CMYK", (40, 30), (0, 200, 100, 0))
    assert office_module.images_to_docx([cmyk_img]).startswith(b"PK\x03\x04")
    assert office_module.images_to_pptx([cmyk_img]).startswith(b"PK\x03\x04")


def test_strip_metadata_preserves_pages():
    pdf_bytes = _make_sample_pdf("Page Order Keep")
    cleaned = pdf_module.strip_pdf_metadata(pdf_bytes)
    assert len(PdfReader(BytesIO(cleaned)).pages) == 1
