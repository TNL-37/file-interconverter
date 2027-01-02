from io import BytesIO
import os
import shutil
import urllib.error
import urllib.request
import uuid

from docx import Document
from PIL import Image, ImageDraw
from pptx import Presentation
from pypdf import PdfReader
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas

import app as app_module
from converters import DISPATCH_TABLE

FORMATS = ("png", "jpeg", "pdf", "docx", "pptx", "txt")
ALL_PAIRS = [(src, dst) for src in FORMATS for dst in FORMATS]
LIBREOFFICE_PAIRS = {
    ("docx", "pdf"),
    ("pptx", "pdf"),
    ("docx", "png"),
    ("docx", "jpeg"),
    ("pptx", "png"),
    ("pptx", "jpeg"),
}
TESSERACT_PAIRS = {
    ("png", "txt"),
    ("jpeg", "txt"),
}
INTEGRATION_PAIRS = LIBREOFFICE_PAIRS | TESSERACT_PAIRS

HAS_SOFFICE = shutil.which("soffice") is not None
HAS_TESSERACT = shutil.which("tesseract") is not None
LIVE_API_URL = os.environ.get("API_BASE_URL", "").strip().rstrip("/")
REQUIRE_INTEGRATION = os.environ.get("REQUIRE_INTEGRATION", "").strip() == "1"

PAIR_PARAMS = [
    pytest.param(
        src,
        dst,
        marks=pytest.mark.integration
        if (src, dst) in INTEGRATION_PAIRS
        else pytest.mark.unit,
    )
    for src, dst in ALL_PAIRS
]


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _post_live_convert(
    base_url: str,
    file_bytes: bytes,
    filename: str,
    target_format: str,
) -> tuple[int, bytes]:
    boundary = f"----fi-{uuid.uuid4().hex}"
    parts = [
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="target_format"\r\n\r\n'
            f"{target_format}\r\n"
        ).encode("utf-8"),
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        + file_bytes
        + b"\r\n",
        f"--{boundary}--\r\n".encode("utf-8"),
    ]
    body = b"".join(parts)
    req = urllib.request.Request(
        f"{base_url}/convert",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def _make_image_bytes(fmt: str, text: str = "HELLO") -> bytes:
    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 40), text, fill=(0, 0, 0))
    buf = BytesIO()
    img.save(buf, format=fmt)
    return buf.getvalue()


def _make_pdf_bytes(text: str = "Hello Regression PDF") -> bytes:
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    c.setFont("Helvetica", 12)
    c.drawString(72, 720, text)
    c.save()
    return buf.getvalue()


def _make_docx_bytes(text: str = "Hello Regression DOCX") -> bytes:
    doc = Document()
    doc.add_paragraph(text)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_pptx_bytes(text: str = "Hello Regression PPTX") -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Slide Title"
    slide.placeholders[1].text = text
    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_fixture(source: str) -> bytes:
    if source == "png":
        return _make_image_bytes("PNG")
    if source == "jpeg":
        return _make_image_bytes("JPEG")
    if source == "pdf":
        return _make_pdf_bytes()
    if source == "docx":
        return _make_docx_bytes()
    if source == "pptx":
        return _make_pptx_bytes()
    if source == "txt":
        return b"Hello Regression TXT\n\nSecond paragraph for slide wrapping."
    raise AssertionError(f"Unexpected source format: {source}")


def _extract_docx_text(data: bytes) -> str:
    doc = Document(BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.extend(cell.text for cell in row.cells)
    return "\n".join(parts)


def _extract_pptx_text(data: bytes) -> str:
    prs = Presentation(BytesIO(data))
    parts = []
    for slide in prs.slides:
        for shape in slide.shapes:
            if shape.has_text_frame:
                parts.append(shape.text_frame.text)
    return "\n".join(parts)


def test_dispatch_table_covers_all_36_pairs():
    assert len(DISPATCH_TABLE) >= 36
    assert set(ALL_PAIRS) <= set(DISPATCH_TABLE.keys())


@pytest.mark.parametrize("source,target", PAIR_PARAMS)
def test_regression_matrix_pair(client, source, target):
    if not LIVE_API_URL and not REQUIRE_INTEGRATION:
        if (source, target) in LIBREOFFICE_PAIRS and not HAS_SOFFICE:
            pytest.skip("LibreOffice (soffice) is not installed locally")
        if (source, target) in TESSERACT_PAIRS and not HAS_TESSERACT:
            pytest.skip("Tesseract OCR is not installed locally")

    payload = _make_fixture(source)
    if LIVE_API_URL:
        status_code, data = _post_live_convert(
            LIVE_API_URL, payload, f"sample.{source}", target
        )
    else:
        resp = client.post(
            "/convert",
            data={
                "file": (BytesIO(payload), f"sample.{source}"),
                "target_format": target,
            },
            content_type="multipart/form-data",
        )
        status_code = resp.status_code
        data = resp.data

    assert status_code == 200, f"{source}->{target} returned {status_code}: {data!r}"
    assert data

    if target == "png":
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        with Image.open(BytesIO(data)) as img:
            assert img.width > 0 and img.height > 0
    elif target == "jpeg":
        assert data.startswith(b"\xff\xd8\xff")
        with Image.open(BytesIO(data)) as img:
            assert img.width > 0 and img.height > 0
    elif target == "pdf":
        assert data.startswith(b"%PDF-")
        reader = PdfReader(BytesIO(data))
        assert len(reader.pages) >= 1
        if source in ("txt", "pdf", "docx", "pptx"):
            pdf_text = "\n".join(page.extract_text() or "" for page in reader.pages)
            assert "Hello" in pdf_text
    elif target == "docx":
        assert data.startswith(b"PK\x03\x04")
        doc = Document(BytesIO(data))
        assert len(doc.paragraphs) > 0 or len(doc.inline_shapes) > 0
        if source in ("txt", "docx", "pptx"):
            assert "Hello" in _extract_docx_text(data)
    elif target == "pptx":
        assert data.startswith(b"PK\x03\x04")
        prs = Presentation(BytesIO(data))
        assert len(prs.slides) >= 1
        if source in ("txt", "docx", "pptx"):
            assert "Hello" in _extract_pptx_text(data)
    elif target == "txt":
        decoded = data.decode("utf-8")
        if source in ("txt", "pdf", "docx", "pptx"):
            assert "Hello" in decoded
