"""Unit tests covering A12 image, Office, PDF, and text conversion fidelity upgrades."""

from __future__ import annotations

from io import BytesIO
import logging
from pathlib import Path
import zipfile

from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from PIL import Image
from pptx import Presentation
from pptx.util import Inches
from pypdf import PdfReader
import pytest
from reportlab.pdfbase import pdfmetrics

from converters import image as image_module
from converters import office as office_module
from converters import pdf as pdf_module
from converters import text as text_module
from converters.registry import convert_file
from validators import ValidationError


def _make_exif_image(
    size: tuple[int, int] = (60, 20),
    orientation: int = 6,
    fmt: str = "JPEG",
) -> bytes:
    img = Image.new("RGB", size, color=(20, 120, 220))
    exif = Image.Exif()
    exif[274] = orientation
    buf = BytesIO()
    img.save(buf, format=fmt, exif=exif.tobytes())
    return buf.getvalue()


def test_exif_transpose_applied_across_image_outputs():
    raw_jpg = _make_exif_image(size=(60, 20), orientation=6, fmt="JPEG")

    for target in ("png", "jpeg"):
        out_bytes, _, _ = image_module.convert_image_bytes(raw_jpg, "photo", target)
        with Image.open(BytesIO(out_bytes)) as out_img:
            assert out_img.size == (20, 60)
            assert out_img.getexif().get(274) in (None, 1)

    pdf_bytes, _, _ = image_module.convert_image_bytes(raw_jpg, "photo", "pdf")
    reader = PdfReader(BytesIO(pdf_bytes))
    box = reader.pages[0].mediabox
    assert float(box.width) < float(box.height)

    docx_bytes, _, _ = convert_file(raw_jpg, "jpeg", "docx", "photo")
    doc = Document(BytesIO(docx_bytes))
    shape = doc.inline_shapes[0]
    assert shape.width < shape.height

    pptx_bytes, _, _ = convert_file(raw_jpg, "jpeg", "pptx", "photo")
    prs = Presentation(BytesIO(pptx_bytes))
    assert prs.slide_width < prs.slide_height


def test_alpha_to_jpeg_and_pdf_composites_onto_white():
    # Transparent RGBA PNG with small center dot
    rgba = Image.new("RGBA", (40, 40), (0, 0, 0, 0))
    rgba.putpixel((20, 20), (10, 10, 10, 255))
    rgba_buf = BytesIO()
    rgba.save(rgba_buf, format="PNG")
    rgba_bytes = rgba_buf.getvalue()

    jpg_bytes, _, _ = image_module.convert_image_bytes(rgba_bytes, "logo", "jpeg")
    with Image.open(BytesIO(jpg_bytes)) as jpg_img:
        r, g, b = jpg_img.getpixel((0, 0))
        assert r >= 250 and g >= 250 and b >= 250

    # Palette PNG with transparency info
    pal_img = Image.new("P", (24, 24), 0)
    pal_img.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
    pal_img.info["transparency"] = 0
    flat_pal = image_module.flatten_to_rgb(pal_img)
    r, g, b = flat_pal.getpixel((0, 0))
    assert (r, g, b) == (255, 255, 255)

    # pack_images single & multi-page ZIP flatten alpha cleanly for JPEG
    la_img = Image.new("LA", (20, 20), (0, 0))
    single_jpg, _, _ = image_module.pack_images([la_img], "sheet", "jpeg")
    with Image.open(BytesIO(single_jpg)) as out_single:
        assert all(c >= 250 for c in out_single.getpixel((0, 0)))

    zip_bytes, _, _ = image_module.pack_images([rgba, la_img], "pages", "jpeg")
    with zipfile.ZipFile(BytesIO(zip_bytes)) as zf:
        for name in sorted(zf.namelist()):
            with Image.open(BytesIO(zf.read(name))) as page_img:
                assert all(c >= 250 for c in page_img.getpixel((0, 0)))

    pdf_bytes, _, _ = image_module.convert_image_bytes(rgba_bytes, "logo", "pdf")
    rendered = pdf_module.render_pdf_pages(pdf_bytes, scale=1.0)[0]
    assert all(c >= 250 for c in rendered.getpixel((0, 0)))


def test_tall_and_wide_images_fit_inside_docx_page_bounds():
    tall = Image.new("RGB", (100, 1200), (200, 60, 60))
    wide = Image.new("RGB", (1200, 100), (60, 160, 220))
    docx_bytes = office_module.images_to_docx([tall, wide])

    doc = Document(BytesIO(docx_bytes))
    sec = doc.sections[0]
    max_w = sec.page_width - sec.left_margin - sec.right_margin
    max_h = sec.page_height - sec.top_margin - sec.bottom_margin
    assert len(doc.inline_shapes) == 2

    for orig, shape in zip((tall, wide), doc.inline_shapes):
        assert 0 < shape.width <= max_w
        assert 0 < shape.height <= max_h
        orig_ratio = orig.size[0] / orig.size[1]
        out_ratio = shape.width / shape.height
        assert out_ratio == pytest.approx(orig_ratio, rel=0.02)


def test_images_to_pptx_preserves_aspect_ratios_on_mixed_pages():
    landscape = Image.new("RGB", (800, 400), (30, 120, 200))
    portrait = Image.new("RGB", (400, 800), (200, 80, 30))
    pptx_bytes = office_module.images_to_pptx([landscape, portrait])

    prs = Presentation(BytesIO(pptx_bytes))
    assert len(prs.slides) == 2

    for orig, slide in zip((landscape, portrait), prs.slides):
        pic = slide.shapes[0]
        assert pic.left >= 0 and pic.top >= 0
        assert pic.left + pic.width <= prs.slide_width + 1
        assert pic.top + pic.height <= prs.slide_height + 1
        assert (pic.width / pic.height) == pytest.approx(
            orig.size[0] / orig.size[1], rel=0.02
        )


def test_text_to_pptx_enforces_max_slides_cap():
    many_paragraphs = "\n".join(f"Paragraph number {i} content" for i in range(10))
    with pytest.raises(ValidationError) as exc_info:
        office_module.text_to_pptx(many_paragraphs, max_chars=25, max_slides=3)
    assert exc_info.value.code == "VALIDATION_ERROR"
    assert "3 slides" in str(exc_info.value)


def test_metric_wrap_respects_string_width_and_breaks_long_tokens():
    font_name = text_module.register_unicode_font()
    max_width = 180.0
    wide_line = "W" * 80
    narrow_line = "i" * 80

    wide_wrapped = text_module.wrap_line_to_width(
        wide_line, max_width, font_name, font_size=10.0
    )
    narrow_wrapped = text_module.wrap_line_to_width(
        narrow_line, max_width, font_name, font_size=10.0
    )

    assert len(wide_wrapped) > len(narrow_wrapped)
    for chunk in wide_wrapped + narrow_wrapped:
        assert pdfmetrics.stringWidth(chunk, font_name, 10.0) <= max_width + 0.01

    spaced = " ".join(["Report"] * 30)
    spaced_wrapped = text_module.wrap_line_to_width(
        spaced, max_width, font_name, font_size=10.0
    )
    assert len(spaced_wrapped) > 1
    assert all(
        pdfmetrics.stringWidth(chunk, font_name, 10.0) <= max_width + 0.01
        for chunk in spaced_wrapped
    )


def test_devanagari_run_splitting_and_pdf_generation():
    assert text_module.contains_devanagari("नमस्ते")
    assert not text_module.contains_devanagari("Hello world")

    runs = text_module.split_font_runs(
        "Hello नमस्ते world", "AppUnicode", "AppDevanagari"
    )
    assert runs == [
        ("Hello ", "AppUnicode"),
        ("नमस्ते ", "AppDevanagari"),
        ("world", "AppUnicode"),
    ]

    pdf_buf = text_module.text_to_pdf("Title: Hello\tनमस्ते दुनिया\nSecond line")
    data = pdf_buf.getvalue()
    assert data.startswith(b"%PDF-")
    assert len(PdfReader(BytesIO(data)).pages) == 1


def test_docx_extracts_headers_footers_textboxes_and_list_markers():
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "Doc Header Alpha"
    doc.sections[0].footer.paragraphs[0].text = "Doc Footer Omega"

    doc.add_paragraph("Body Heading")
    doc.add_paragraph("Style Bullet One", style="List Bullet")
    doc.add_paragraph("Style Number One", style="List Number")
    doc.add_paragraph("Style Number Two", style="List Number")

    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "ColA"
    table.cell(0, 1).text = "ColB"

    # Inject a textbox inside mc:Choice and a duplicate inside mc:Fallback
    txbx_xml = parse_xml(
        f"<w:p {nsdecls('w')} "
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        "  <w:r>"
        "    <mc:AlternateContent>"
        '      <mc:Choice Requires="wps">'
        "        <w:txbxContent>"
        "          <w:p><w:r><w:t>Choice TextBox Note</w:t></w:r></w:p>"
        "        </w:txbxContent>"
        "      </mc:Choice>"
        "      <mc:Fallback>"
        "        <w:txbxContent>"
        "          <w:p><w:r><w:t>Fallback Duplicate Ignored</w:t></w:r></w:p>"
        "        </w:txbxContent>"
        "      </mc:Fallback>"
        "    </mc:AlternateContent>"
        "  </w:r>"
        "</w:p>"
    )
    doc.element.body.append(txbx_xml)

    # Inject a raw XML numPr bullet paragraph
    num_para = parse_xml(
        f"<w:p {nsdecls('w')}>"
        '  <w:pPr><w:numPr><w:ilvl w:val="1"/><w:numId w:val="99"/></w:numPr></w:pPr>'
        "  <w:r><w:t>Nested XML Bullet</w:t></w:r>"
        "</w:p>"
    )
    doc.element.body.append(num_para)

    buf = BytesIO()
    doc.save(buf)
    extracted = text_module.extract_text(buf.getvalue(), "docx")

    assert "Doc Header Alpha" in extracted
    assert "Doc Footer Omega" in extracted
    assert "Body Heading" in extracted
    assert "• Style Bullet One" in extracted
    assert "1. Style Number One" in extracted
    assert "2. Style Number Two" in extracted
    assert "ColA | ColB" in extracted
    assert "Choice TextBox Note" in extracted
    assert "Fallback Duplicate Ignored" not in extracted
    assert "  • Nested XML Bullet" in extracted


def test_pptx_extracts_grouped_shapes_tables_and_speaker_notes():
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])

    group = slide.shapes.add_group_shape()
    tb = group.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(3), Inches(1))
    tb.text_frame.text = "Grouped Shape Text"

    tbl_shape = slide.shapes.add_table(
        1, 2, Inches(0.5), Inches(2), Inches(4), Inches(1)
    )
    tbl_shape.table.cell(0, 0).text = "Metric"
    tbl_shape.table.cell(0, 1).text = "Value"

    slide.notes_slide.notes_text_frame.text = "Presenter reminder note"

    buf = BytesIO()
    prs.save(buf)
    extracted = text_module.extract_text(buf.getvalue(), "pptx")

    assert "Grouped Shape Text" in extracted
    assert "Metric | Value" in extracted
    assert "[Notes] Presenter reminder note" in extracted


def test_pdf_to_docx_fallback_logs_warning_without_leaking_error_text(
    monkeypatch, caplog
):
    pdf_bytes, _, _ = convert_file(b"Fallback PDF text", "txt", "pdf", "doc")

    def _boom(*_args, **_kwargs):
        raise RuntimeError("SECRET_INTERNAL_PATH_999")

    monkeypatch.setattr(pdf_module, "Pdf2DocxConverter", _boom)
    with caplog.at_level(logging.WARNING, logger="file-interconverter"):
        docx_bytes = pdf_module.pdf_to_docx(pdf_bytes)

    assert docx_bytes.startswith(b"PK\x03\x04")
    assert "SECRET_INTERNAL_PATH_999" not in caplog.text
    events = [
        getattr(rec, "event", {})
        for rec in caplog.records
        if rec.message == "pdf_to_docx_fallback"
    ]
    assert events and events[0]["error_type"] == "RuntimeError"


def test_dockerfile_installs_devanagari_font():
    dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "fonts-lohit-deva" in dockerfile
