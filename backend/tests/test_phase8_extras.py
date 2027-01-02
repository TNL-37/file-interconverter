"""Unit and API tests for extended conversions (Phase 8A) and /image/edit."""

from __future__ import annotations

from io import BytesIO
import json
import zipfile

from docx import Document
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas as rl_canvas

import app as app_module
from converters import convert_file, registry
from converters.image import is_heif_available
from validators import ValidationError, validate_file_content

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client
    app_module.limiter.reset()


def _make_png(width: int = 120, height: int = 80, rgba: bool = True) -> bytes:
    mode = "RGBA" if rgba else "RGB"
    color = (30, 140, 220, 200) if rgba else (30, 140, 220)
    im = Image.new(mode, (width, height), color)
    buf = BytesIO()
    im.save(buf, format="PNG")
    return buf.getvalue()


def _make_docx() -> bytes:
    doc = Document()
    doc.add_heading("Release Notes", level=1)
    p = doc.add_paragraph()
    r = p.add_run("Bold summary")
    r.bold = True
    tbl = doc.add_table(rows=2, cols=2)
    tbl.rows[0].cells[0].text = "Key"
    tbl.rows[0].cells[1].text = "Value"
    tbl.rows[1].cells[0].text = "Ver"
    tbl.rows[1].cells[1].text = "2.0"
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _make_pptx() -> bytes:
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "Roadmap"
    slide.placeholders[1].text = "Ship Image Studio"
    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def _make_pdf_text(text: str = "Quarterly Report 2027") -> bytes:
    buf = BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=letter)
    c.drawString(72, 720, text)
    c.showPage()
    c.save()
    return buf.getvalue()


def test_tabular_triangle_csv_json_pdf_txt():
    csv_in = b"code,name,qty\n00123,Widget,4\n00456,Gadget,7\n"
    json_bytes, out_name, _ = convert_file(csv_in, "csv", "json", "items")
    assert out_name == "items.json"
    rows = json.loads(json_bytes.decode("utf-8"))
    assert rows == [
        {"code": "00123", "name": "Widget", "qty": "4"},
        {"code": "00456", "name": "Gadget", "qty": "7"},
    ]

    csv_back, csv_name, _ = convert_file(json_bytes, "json", "csv", "items")
    assert csv_name == "items.csv"
    csv_text = csv_back.decode("utf-8")
    assert "code,name,qty" in csv_text
    assert "00123,Widget,4" in csv_text

    # Multi-table JSON -> ZIP of CSVs
    multi_json = json.dumps({"Alpha": [{"k": "=1+1"}], "Beta": [{"k": "ok"}]}).encode(
        "utf-8"
    )
    zip_bytes, zip_name, _ = convert_file(multi_json, "json", "csv", "bundle")
    assert zip_name.endswith(".zip")
    with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
        assert "bundle_Alpha.csv" in zf.namelist()
        assert "'=1+1" in zf.read("bundle_Alpha.csv").decode("utf-8")

    # JSON -> PDF & JSON -> TXT
    pdf_bytes, _, _ = convert_file(json_bytes, "json", "pdf", "items")
    assert pdf_bytes.startswith(b"%PDF-")
    txt_bytes, _, _ = convert_file(json_bytes, "json", "txt", "items")
    assert '"code": "00123"' in txt_bytes.decode("utf-8")


def test_markup_and_document_extras_strip_unsafe_html():
    txt_html, _, _ = convert_file(
        b"Hello <script>x</script>\n\nLine two", "txt", "html", "t"
    )
    txt_html_str = txt_html.decode("utf-8")
    assert "Content-Security-Policy" in txt_html_str
    assert "<script>x</script>" not in txt_html_str
    assert "&lt;script&gt;x&lt;/script&gt;" in txt_html_str

    dirty_html = (
        b"<html><head><style>body{display:none}</style></head>"
        b"<body><h1>Title</h1><script>evil()</script>"
        b"<p>Hello <strong>world</strong>!</p>"
        b"<ul><li>One</li><li>Two</li></ul>"
        b"<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
        b"</body></html>"
    )
    html_txt, _, _ = convert_file(dirty_html, "html", "txt", "page")
    plain = html_txt.decode("utf-8")
    assert "Title" in plain and "Hello world!" in plain and "evil()" not in plain

    html_md, _, _ = convert_file(dirty_html, "html", "md", "page")
    md = html_md.decode("utf-8")
    assert "# Title" in md
    assert "**world**" in md
    assert "- One" in md
    assert "| A | B |" in md
    assert "evil()" not in md

    docx_bytes = _make_docx()
    docx_html, _, _ = convert_file(docx_bytes, "docx", "html", "notes")
    assert "<h1>Release Notes</h1>" in docx_html.decode("utf-8")
    assert "<table>" in docx_html.decode("utf-8")

    pptx_md, _, _ = convert_file(_make_pptx(), "pptx", "md", "deck")
    p_md = pptx_md.decode("utf-8")
    assert "## 1. Roadmap" in p_md
    assert "- Ship Image Studio" in p_md

    pdf_md, _, _ = convert_file(_make_pdf_text(), "pdf", "md", "report")
    assert "Quarterly Report 2027" in pdf_md.decode("utf-8")


def test_ico_roundtrip_and_spoof_rejection():
    png_bytes = _make_png(100, 60, rgba=True)
    ico_bytes, ico_name, ico_mime = convert_file(png_bytes, "png", "ico", "favicon")
    assert ico_name == "favicon.ico"
    assert ico_mime == "image/x-icon"
    assert validate_file_content(ico_bytes, "ico") == "ico"

    png_back, png_name, _ = convert_file(ico_bytes, "ico", "png", "favicon")
    assert png_name == "favicon.png"
    assert png_back.startswith(b"\x89PNG\r\n\x1a\n")

    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(b"NOT_AN_ICO", "ico")
    assert exc_info.value.code == "CONTENT_MISMATCH"

    # Optional pillow-heif adds 48 HEIC/HEIF routes (189 with it, 141 without)
    expected_min = 180 if is_heif_available() else 140
    assert len(registry.DISPATCH_TABLE) >= expected_min


def test_image_edit_endpoint_crop_resize_rotate_flip_gray_and_validation(client):
    png_bytes = _make_png(200, 100, rgba=True)
    resp = client.post(
        "/image/edit",
        data={
            "file": (BytesIO(png_bytes), "photo.png"),
            "rotate": "90",
            "flip_h": "true",
            "grayscale": "true",
            "crop_x": "10",
            "crop_y": "10",
            "crop_w": "60",
            "crop_h": "80",
            "width": "30",
            "keep_aspect": "true",
            "target_format": "webp",
            "quality": "70",
            "output_name": "Avatar",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.headers["X-Output-Dimensions"] == "30x40"
    assert 'filename="Avatar.webp"' in resp.headers["Content-Disposition"]
    assert resp.headers["X-Original-Size"] == str(len(png_bytes))
    with Image.open(BytesIO(resp.data)) as out_im:
        assert out_im.size == (30, 40)

    # Crop out of bounds -> 400
    r_bad_crop = client.post(
        "/image/edit",
        data={
            "file": (BytesIO(png_bytes), "photo.png"),
            "crop_x": "0",
            "crop_y": "0",
            "crop_w": "999",
            "crop_h": "10",
        },
        content_type="multipart/form-data",
    )
    assert r_bad_crop.status_code == 400

    # Partial crop fields -> 400
    r_partial = client.post(
        "/image/edit",
        data={
            "file": (BytesIO(png_bytes), "photo.png"),
            "crop_x": "10",
            "crop_w": "20",
        },
        content_type="multipart/form-data",
    )
    assert r_partial.status_code == 400

    # Image Studio rejects non-image PDF -> 400/415
    r_pdf = client.post(
        "/image/edit",
        data={"file": (BytesIO(_make_pdf_text()), "doc.pdf")},
        content_type="multipart/form-data",
    )
    assert r_pdf.status_code == 400
    assert r_pdf.get_json()["error"]["code"] == "UNSUPPORTED_FORMAT"

    # Quick sanity check on PDF metadata count unchanged
    assert len(PdfReader(BytesIO(_make_pdf_text())).pages) == 1
