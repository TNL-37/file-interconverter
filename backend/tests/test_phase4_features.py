"""Unit and API tests for Phase 4 conversion features and PDF tools."""

from __future__ import annotations

from datetime import date
from io import BytesIO
import json
import random
import zipfile

from docx import Document
import openpyxl
from PIL import Image
from pypdf import PdfReader, PdfWriter
import pytest
from reportlab.lib.pagesizes import letter
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as rl_canvas

import app as app_module
from converters import (
    convert_file,
    image as image_module,
    markup as markup_module,
    ocr as ocr_module,
    options as options_module,
    pdf as pdf_module,
    spreadsheet as spreadsheet_module,
)
from validators import ValidationError, validate_file_content

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client
    app_module.limiter.reset()


def _make_multipage_pdf(pages: int = 3) -> bytes:
    buf = BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=letter)
    for idx in range(1, pages + 1):
        c.setFont("Helvetica", 16)
        c.drawString(72, 720, f"Phase 4 Page {idx}")
        c.showPage()
    c.save()
    return buf.getvalue()


def _make_compressible_pdf() -> bytes:
    rng = random.Random(7)
    img = Image.new("RGB", (640, 480))
    img.putdata(
        [
            (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
            for _ in range(640 * 480)
        ]
    )
    img_buf = BytesIO()
    img.save(img_buf, format="PNG")
    pdf_buf = BytesIO()
    c = rl_canvas.Canvas(pdf_buf, pagesize=letter)
    c.setFont("Helvetica", 12)
    c.drawString(72, 740, "Searchable invoice text 2027")
    c.drawImage(
        ImageReader(BytesIO(img_buf.getvalue())), 72, 240, width=480, height=360
    )
    c.showPage()
    c.save()
    return pdf_buf.getvalue()


def _make_sample_xlsx(*, multi_sheet: bool = True, with_formula: bool = False) -> bytes:
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "Sales"
    ws1.append(["Code", "Item", "Qty", "Date", "Total"])
    ws1.append(
        [
            "00123",
            "नमस्ते widget",
            4,
            date(2027, 1, 2),
            "=C2*10" if with_formula else 40,
        ]
    )
    ws1.append(["00456", None, 2.5, date(2027, 1, 3), 25.5])
    if multi_sheet:
        ws2 = wb.create_sheet("Notes")
        ws2.append(["Author", "Comment"])
        ws2.append(["Alice", "=SUM(1,2)" if with_formula else "All good"])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_rgba_image(fmt: str, size: tuple[int, int] = (32, 24)) -> bytes:
    img = Image.new("RGBA", size, (30, 120, 220, 140))
    buf = BytesIO()
    save_img = (
        img if fmt in ("PNG", "WEBP", "AVIF", "TIFF", "HEIF") else img.convert("RGB")
    )
    save_img.save(buf, format=fmt)
    return buf.getvalue()


# --- 1. PDF compression, split, info/thumbnails, organize ---


def test_pdf_compress_reduces_size_preserves_text_and_warns_when_larger(client):
    big_pdf = _make_compressible_pdf()
    low_bytes, low_stats = pdf_module.compress_pdf(big_pdf, level="low")
    high_bytes, high_stats = pdf_module.compress_pdf(big_pdf, level="high")
    assert len(high_bytes) < len(big_pdf)
    assert len(high_bytes) <= len(low_bytes)
    assert high_stats["reduction_pct"] > 0
    assert high_stats["size_increased"] is False
    assert low_stats["level"] == "low"
    txt = PdfReader(BytesIO(high_bytes)).pages[0].extract_text() or ""
    assert "Searchable invoice text 2027" in txt

    resp = client.post(
        "/pdf/compress",
        data={
            "file": (BytesIO(big_pdf), "report.pdf"),
            "level": "high",
            "quality": "30",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.data.startswith(b"%PDF-")
    assert int(resp.headers["X-Original-Size"]) == len(big_pdf)
    assert int(resp.headers["X-Compressed-Size"]) == len(resp.data)
    assert float(resp.headers["X-Size-Reduction-Pct"]) > 0

    # Tiny blank PDF cannot shrink further -> warning emitted and original returned
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    tiny_buf = BytesIO()
    writer.write(tiny_buf)
    tiny_pdf = tiny_buf.getvalue()
    r_tiny = client.post(
        "/pdf/compress",
        data={"file": (BytesIO(tiny_pdf), "tiny.pdf"), "level": "balanced"},
        content_type="multipart/form-data",
    )
    assert r_tiny.status_code == 200
    assert r_tiny.data == tiny_pdf
    warns = json.loads(r_tiny.headers["X-Conversion-Warnings"])
    assert warns[0]["code"] == "PDF_COMPRESS_NO_REDUCTION"

    r_bad = client.post(
        "/pdf/compress",
        data={"file": (BytesIO(tiny_pdf), "tiny.pdf"), "level": "extreme"},
        content_type="multipart/form-data",
    )
    assert r_bad.status_code == 400
    assert r_bad.get_json()["error"]["code"] == "VALIDATION_ERROR"


def test_pdf_split_each_range_and_every_n(client):
    src_pdf = _make_multipage_pdf(5)

    r_each = client.post(
        "/pdf/split",
        data={"file": (BytesIO(src_pdf), "deck.pdf"), "split_mode": "each"},
        content_type="multipart/form-data",
    )
    assert r_each.status_code == 200
    with zipfile.ZipFile(BytesIO(r_each.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["part_count"] == 5
        assert manifest["parts"][0]["filename"] == "deck_page_01.pdf"

    r_range = client.post(
        "/pdf/split",
        data={
            "file": (BytesIO(src_pdf), "deck.pdf"),
            "split_mode": "range",
            "page_range": "1-2; 3, 5",
        },
        content_type="multipart/form-data",
    )
    assert r_range.status_code == 200
    with zipfile.ZipFile(BytesIO(r_range.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["part_count"] == 2
        assert manifest["parts"][0]["pages"] == [1, 2]
        assert manifest["parts"][1]["pages"] == [3, 5]

    r_every = client.post(
        "/pdf/split",
        data={
            "file": (BytesIO(src_pdf), "deck.pdf"),
            "split_mode": "every_n",
            "split_every": "2",
        },
        content_type="multipart/form-data",
    )
    assert r_every.status_code == 200
    with zipfile.ZipFile(BytesIO(r_every.data)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["part_count"] == 3
        assert [p["page_count"] for p in manifest["parts"]] == [2, 2, 1]

    r_bad = client.post(
        "/pdf/split",
        data={
            "file": (BytesIO(src_pdf), "deck.pdf"),
            "split_mode": "every_n",
            "split_every": "abc",
        },
        content_type="multipart/form-data",
    )
    assert r_bad.status_code == 400


def test_pdf_info_thumbnails_and_organize_preserve_original(client):
    src_pdf = _make_multipage_pdf(3)
    snapshot = bytes(src_pdf)

    r_info = client.post(
        "/pdf/info",
        data={"file": (BytesIO(src_pdf), "doc.pdf"), "thumbnails": "true"},
        content_type="multipart/form-data",
    )
    assert r_info.status_code == 200
    info = r_info.get_json()
    assert info["page_count"] == 3
    assert info["pages"][0]["thumbnail"].startswith("data:image/png;base64,")

    r_nothumb = client.post(
        "/pdf/info",
        data={"file": (BytesIO(src_pdf), "doc.pdf"), "thumbnails": "false"},
        content_type="multipart/form-data",
    )
    assert r_nothumb.status_code == 200
    assert r_nothumb.get_json()["pages"][0]["thumbnail"] is None

    # Reorder, remove page 2, duplicate page 1 with independent rotation
    ops = [
        {"page": 3, "rotate": 0},
        {"page": 1, "rotate": 90},
        {"page": 1, "rotate": 180},
    ]
    r_org = client.post(
        "/pdf/organize",
        data={
            "file": (BytesIO(src_pdf), "doc.pdf"),
            "operations": json.dumps(ops),
            "output_name": "Rebuilt",
        },
        content_type="multipart/form-data",
    )
    assert r_org.status_code == 200
    assert 'filename="Rebuilt.pdf"' in r_org.headers["Content-Disposition"]
    out_reader = PdfReader(BytesIO(r_org.data))
    assert len(out_reader.pages) == 3
    assert "Page 3" in (out_reader.pages[0].extract_text() or "")
    assert int(out_reader.pages[1].get("/Rotate", 0)) == 90
    assert int(out_reader.pages[2].get("/Rotate", 0)) == 180
    assert src_pdf == snapshot

    for bad_ops in ("not-json", "[]", '[{"page": 99}]', '[{"page": 1, "rotate": 45}]'):
        r_err = client.post(
            "/pdf/organize",
            data={"file": (BytesIO(src_pdf), "doc.pdf"), "operations": bad_ops},
            content_type="multipart/form-data",
        )
        assert r_err.status_code == 400


# --- 2. Spreadsheet conversion ---


def test_spreadsheet_conversions_multisheet_unicode_dates_zeros_and_formulas(client):
    xlsx_bytes = _make_sample_xlsx(multi_sheet=True, with_formula=True)

    # /spreadsheet/sheets lists all worksheets
    r_sheets = client.post(
        "/spreadsheet/sheets",
        data={"file": (BytesIO(xlsx_bytes), "book.xlsx")},
        content_type="multipart/form-data",
    )
    assert r_sheets.status_code == 200
    assert r_sheets.get_json()["sheets"] == ["Sales", "Notes"]

    # Multi-sheet XLSX -> CSV returns ZIP + warning + uncached formula warning
    r_csv_zip = client.post(
        "/convert",
        data={
            "file": (BytesIO(xlsx_bytes), "book.xlsx"),
            "target_format": "csv",
            "delimiter": ";",
        },
        content_type="multipart/form-data",
    )
    assert r_csv_zip.status_code == 200
    warns = json.loads(r_csv_zip.headers["X-Conversion-Warnings"])
    codes = {w["code"] for w in warns}
    assert "XLSX_MULTI_SHEET_ZIP" in codes
    assert "XLSX_FORMULA_UNCACHED" in codes
    with zipfile.ZipFile(BytesIO(r_csv_zip.data)) as zf:
        sales_csv = zf.read("book_Sales.csv").decode("utf-8")
        assert "Code;Item;Qty;Date;Total" in sales_csv
        assert "00123;नमस्ते widget;4;2027-01-02;" in sales_csv

    # Selected worksheet + formulas mode
    r_formula = client.post(
        "/convert",
        data={
            "file": (BytesIO(xlsx_bytes), "book.xlsx"),
            "target_format": "csv",
            "sheet": "Sales",
            "formula_mode": "formulas",
        },
        content_type="multipart/form-data",
    )
    assert r_formula.status_code == 200
    csv_txt = r_formula.get_data(as_text=True)
    # Formula prefix is neutralized with leading apostrophe for CSV safety
    assert "'=C2*10" in csv_txt

    # XLSX -> JSON (multi-sheet object) and JSON -> XLSX roundtrip
    json_bytes, _, _ = convert_file(
        xlsx_bytes, "xlsx", "json", "book", formula_mode="values"
    )
    parsed_json = json.loads(json_bytes.decode("utf-8"))
    assert set(parsed_json.keys()) == {"Sales", "Notes"}
    assert parsed_json["Sales"][0]["Code"] == "00123"
    assert parsed_json["Sales"][0]["Date"] == "2027-01-02"
    assert parsed_json["Sales"][1]["Item"] is None

    rebuilt_xlsx, _, _ = convert_file(json_bytes, "json", "xlsx", "rebuilt")
    wb = openpyxl.load_workbook(BytesIO(rebuilt_xlsx))
    try:
        assert wb.sheetnames == ["Sales", "Notes"]
        assert wb["Sales"]["A2"].value == "00123"
    finally:
        wb.close()

    # CSV -> XLSX preserves leading zeros, numbers, ISO dates, and neutralizes formulas
    csv_in = "zip,count,day,formula\n00701,12,2027-01-02,=1+1\n".encode("utf-8")
    out_xlsx, _, _ = convert_file(csv_in, "csv", "xlsx", "data")
    wb2 = openpyxl.load_workbook(BytesIO(out_xlsx))
    try:
        ws = wb2["Sheet1"]
        assert ws["A2"].value == "00701"
        assert ws["A2"].number_format == "@"
        assert ws["B2"].value == 12
        assert str(ws["C2"].value).startswith("2027-01-02")
        assert ws["D2"].value == "'=1+1"
    finally:
        wb2.close()

    # XLSX -> PDF and CSV -> PDF
    xlsx_pdf, _, _ = convert_file(xlsx_bytes, "xlsx", "pdf", "book")
    csv_pdf, _, _ = convert_file(csv_in, "csv", "pdf", "data")
    assert xlsx_pdf.startswith(b"%PDF-")
    assert csv_pdf.startswith(b"%PDF-")

    # Bad JSON structure & invalid delimiter rejected
    with pytest.raises(ValidationError):
        convert_file(b'{"a": "not-an-array"}', "json", "xlsx", "bad")
    with pytest.raises(ValidationError):
        spreadsheet_module.validate_csv_delimiter("!")


# --- 3. Modern image formats ---


def test_modern_image_formats_multipage_tiff_and_validation():
    avail = image_module.get_available_image_formats()
    for required in ("png", "jpeg", "webp", "avif", "bmp", "tiff"):
        assert required in avail

    # Roundtrip WebP, AVIF, BMP, TIFF (plus HEIC/HEIF when installed)
    targets = ["webp", "avif", "bmp", "tiff"]
    if image_module.is_heif_available():
        targets.extend(["heic", "heif"])

    png_rgba = _make_rgba_image("PNG")
    for tgt in targets:
        assert validate_file_content(png_rgba, "png") == "png"
        out_bytes, out_name, _ = convert_file(
            png_rgba, "png", tgt, "sample", quality=70
        )
        assert out_name == f"sample.{tgt}"
        assert validate_file_content(out_bytes, tgt) == tgt
        with Image.open(BytesIO(out_bytes)) as im:
            assert im.size == (32, 24)
            if tgt in ("webp", "avif"):
                assert "A" in im.mode

    # Multi-page TIFF -> TIFF preserves frames; -> PNG returns ZIP with 2 frames; -> PDF has 2 pages
    f1 = Image.new("RGB", (20, 16), (255, 0, 0))
    f2 = Image.new("RGB", (20, 16), (0, 255, 0))
    tbuf = BytesIO()
    f1.save(tbuf, format="TIFF", save_all=True, append_images=[f2])
    multi_tiff = tbuf.getvalue()

    tiff_out, _, _ = convert_file(multi_tiff, "tiff", "tiff", "multi")
    with Image.open(BytesIO(tiff_out)) as reopened:
        assert getattr(reopened, "n_frames", 1) == 2

    png_zip, zip_name, _ = convert_file(multi_tiff, "tiff", "png", "multi")
    assert zip_name.endswith(".zip")
    with zipfile.ZipFile(BytesIO(png_zip)) as zf:
        assert len(zf.namelist()) == 2

    pdf_out, _, _ = convert_file(multi_tiff, "tiff", "pdf", "multi")
    assert len(PdfReader(BytesIO(pdf_out)).pages) == 2

    # Spoofed magic bytes rejected
    for ext in ("webp", "avif", "bmp", "tiff", "heic", "heif"):
        if ext in avail:
            with pytest.raises(ValidationError) as exc_info:
                validate_file_content(b"NOT_AN_IMAGE_PAYLOAD", ext)
            assert exc_info.value.code == "CONTENT_MISMATCH"


# --- 4. Markdown, safe offline HTML, DOCX, TXT, PDF ---


def test_markup_conversions_and_offline_html_safety():
    md_bytes = (
        "# Heading One\n\n"
        "Paragraph with **bold**, *italic*, and `code`.\n\n"
        "- Bullet item\n\n"
        "| Name | Score |\n"
        "| --- | --- |\n"
        "| Alice | 98 |\n\n"
        "<script>alert('xss')</script>\n"
    ).encode("utf-8")

    html_bytes = markup_module.markdown_to_html(md_bytes, title="Report")
    html_text = html_bytes.decode("utf-8")
    assert "<h1>Heading One</h1>" in html_text
    assert "<script>alert" not in html_text
    assert "Content-Security-Policy" in html_text
    assert "<table>" in html_text

    md_pdf, _, _ = convert_file(md_bytes, "md", "pdf", "note")
    assert md_pdf.startswith(b"%PDF-")

    md_docx, _, _ = convert_file(md_bytes, "md", "docx", "note")
    assert md_docx.startswith(b"PK\x03\x04")
    doc = Document(BytesIO(md_docx))
    assert any("Heading One" in p.text for p in doc.paragraphs)
    assert len(doc.tables) == 1

    docx_md, _, _ = convert_file(md_docx, "docx", "md", "note")
    docx_md_txt = docx_md.decode("utf-8")
    assert "# Heading One" in docx_md_txt
    assert "**bold**" in docx_md_txt
    assert "| Name | Score |" in docx_md_txt

    txt_md, _, _ = convert_file(b"# raw heading\nplain line\n", "txt", "md", "plain")
    assert txt_md.decode("utf-8").startswith("\\# raw heading")

    # Offline HTML -> PDF strips script/style/iframe safely
    dirty_html = (
        b"<html><head><style>body{color:red}</style></head>"
        b"<body><h1>Safe Title</h1><script>evil()</script>"
        b'<iframe src="http://169.254.169.254/"></iframe>'
        b"<p>Allowed paragraph.</p></body></html>"
    )
    html_pdf, _, _ = convert_file(dirty_html, "html", "pdf", "page")
    extracted = PdfReader(BytesIO(html_pdf)).pages[0].extract_text() or ""
    assert "Safe Title" in extracted
    assert "Allowed paragraph." in extracted
    assert "evil()" not in extracted

    # Binary NUL bytes and malformed JSON rejected
    for ext in ("md", "html", "csv", "json"):
        with pytest.raises(ValidationError) as exc_info:
            validate_file_content(b"bad\x00data", ext)
        assert exc_info.value.code == "CONTENT_MISMATCH"
    with pytest.raises(ValidationError):
        validate_file_content(b"{not valid json", "json")


# --- 5. OCR preprocessing, OSD auto-orientation, searchable PDF, language warnings ---


def test_ocr_enhancements_searchable_pdf_and_lang_warnings(client, monkeypatch):
    ocr_module.reset_ocr_lang_cache()
    monkeypatch.setattr(
        ocr_module.pytesseract, "get_languages", lambda config="": ["eng"]
    )
    monkeypatch.setattr(
        ocr_module.pytesseract,
        "image_to_osd",
        lambda _img: "Orientation in degrees: 90\nRotate: 90\n",
    )
    seen: list[tuple[tuple[int, int], str]] = []

    def fake_to_str(im, lang="eng"):
        seen.append((im.size, lang))
        return "Detected text"

    def fake_to_pdf(_im, lang="eng", extension="pdf"):
        assert extension == "pdf"
        buf = BytesIO()
        c = rl_canvas.Canvas(buf, pagesize=(100, 100))
        c.drawString(10, 50, f"Searchable:{lang}")
        c.showPage()
        c.save()
        return buf.getvalue()

    monkeypatch.setattr(ocr_module.pytesseract, "image_to_string", fake_to_str)
    monkeypatch.setattr(ocr_module.pytesseract, "image_to_pdf_or_hocr", fake_to_pdf)

    # Preprocess & auto-orient rotate 40x20 -> 20x40 and run OCR
    raw_img = Image.new("RGB", (40, 20), (255, 255, 255))
    text, deg = ocr_module.run_image_ocr(
        raw_img, lang="eng", preprocess=True, auto_orient=True
    )
    assert text == "Detected text"
    assert deg == 90
    assert seen[0] == ((20, 40), "eng")

    # Image -> searchable PDF via /convert mode=ocr emits notice & warns missing Hindi pack
    png_buf = BytesIO()
    raw_img.save(png_buf, format="PNG")
    r_spdf = client.post(
        "/convert",
        data={
            "file": (BytesIO(png_buf.getvalue()), "scan.png"),
            "target_format": "pdf",
            "mode": "ocr",
            "ocr_lang": "eng+hin",
            "ocr_preprocess": "true",
            "ocr_auto_orient": "true",
        },
        content_type="multipart/form-data",
    )
    assert r_spdf.status_code == 200
    assert r_spdf.data.startswith(b"%PDF-")
    extracted = PdfReader(BytesIO(r_spdf.data)).pages[0].extract_text() or ""
    assert "Searchable:eng+hin" in extracted
    warns = json.loads(r_spdf.headers["X-Conversion-Warnings"])
    codes = {w["code"] for w in warns}
    assert "OCR_LANG_MISSING" in codes
    assert "OCR_SEARCHABLE_PDF_NOTICE" in codes

    # Scanned PDF -> searchable PDF via mode=ocr
    src_pdf = _make_multipage_pdf(2)
    r_pdf_ocr = client.post(
        "/convert",
        data={
            "file": (BytesIO(src_pdf), "scan.pdf"),
            "target_format": "pdf",
            "mode": "ocr",
        },
        content_type="multipart/form-data",
    )
    assert r_pdf_ocr.status_code == 200
    assert len(PdfReader(BytesIO(r_pdf_ocr.data)).pages) == 2

    # Ensure option context resets cleanly
    assert options_module.get_ocr_preprocess() is False
    assert options_module.get_ocr_auto_orient() is False
    ocr_module.reset_ocr_lang_cache()
