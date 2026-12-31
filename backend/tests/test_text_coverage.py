"""Unit tests covering edge-case branches in converters.text."""

from __future__ import annotations

from io import BytesIO
from types import SimpleNamespace

from docx import Document
from docx.oxml import parse_xml
from pypdf import PdfReader
import pytest

from converters import text as text_mod

pytestmark = pytest.mark.unit


def test_localname_non_string_and_unqualified():
    assert text_mod._localname(None) == ""
    assert text_mod._localname(123) == ""
    assert text_mod._localname("paragraph") == "paragraph"
    assert text_mod._localname("{urn:example}body") == "body"


def test_font_registration_error_and_pre_registered_paths(monkeypatch):
    def _boom_ttfont(*_args, **_kwargs):
        raise OSError("corrupt font file")

    text_mod.reset_font_cache()
    try:
        monkeypatch.setattr(text_mod.os.path, "exists", lambda _p: True)
        monkeypatch.setattr(text_mod, "TTFont", _boom_ttfont)
        monkeypatch.setattr(text_mod.pdfmetrics, "getRegisteredFontNames", lambda: [])
        assert text_mod.register_unicode_font() == "Helvetica"

        # Single TTF candidate (subfont_index=None) failing gracefully
        monkeypatch.setattr(
            text_mod, "_DEVANAGARI_CANDIDATES", [("/fake/deva.ttf", None)]
        )
        assert text_mod.register_devanagari_font() is None

        # Font already registered before cache warm-up
        text_mod.reset_font_cache()
        monkeypatch.setattr(
            text_mod.pdfmetrics,
            "getRegisteredFontNames",
            lambda: [text_mod._DEVANAGARI_FONT_NAME],
        )
        assert text_mod.register_devanagari_font() == text_mod._DEVANAGARI_FONT_NAME
    finally:
        text_mod.reset_font_cache()


def test_text_to_pdf_breaks_long_word_after_short_word_and_paginates():
    long_token = "X" * 160
    content = "\n".join([f"lead {long_token}"] + [f"Line {i}" for i in range(110)])
    pdf_buf = text_mod.text_to_pdf(content)
    reader = PdfReader(pdf_buf)
    assert len(reader.pages) >= 2


def test_build_docx_numbering_map_handles_missing_and_malformed_xml():
    class _NoNumberingPart:
        @property
        def numbering_part(self):
            raise AttributeError("missing numbering.xml")

    assert (
        text_mod._build_docx_numbering_map(SimpleNamespace(part=_NoNumberingPart()))
        == {}
    )

    xml = (
        '<w:numbering xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '  <w:abstractNum><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
        '  <w:abstractNum w:abstractNumId="1">'
        '    <w:lvl w:ilvl="not-an-int"><w:numFmt w:val="decimal"/></w:lvl>'
        "  </w:abstractNum>"
        '  <w:num><w:abstractNumId w:val="1"/></w:num>'
        '  <w:num w:numId="5"/>'
        '  <w:num w:numId="6"><w:abstractNumId/></w:num>'
        '  <w:num w:numId="7"><w:abstractNumId w:val="1"/></w:num>'
        "</w:numbering>"
    )
    fake_doc = SimpleNamespace(
        part=SimpleNamespace(numbering_part=SimpleNamespace(element=parse_xml(xml)))
    )
    assert text_mod._build_docx_numbering_map(fake_doc) == {("7", 0): "decimal"}


def test_alpha_and_ordered_marker_helpers():
    assert text_mod._int_to_alpha(1) == "a"
    assert text_mod._int_to_alpha(26) == "z"
    assert text_mod._int_to_alpha(27) == "aa"
    assert text_mod._int_to_alpha(28, upper=True) == "AB"

    assert text_mod._format_ordered_marker(2, "lowerLetter") == "b. "
    assert text_mod._format_ordered_marker(3, "upperLetter") == "C. "
    assert text_mod._format_ordered_marker(4, "decimal") == "4. "


def test_extract_text_docx_nested_ordered_lists_and_bad_ilvl(monkeypatch):
    doc = Document()
    entries = [
        ("bad", "First root"),
        ("1", "Nested child"),
        ("0", "Second root"),
    ]
    for ilvl_val, label in entries:
        p = doc.add_paragraph(label)
        p._p.get_or_add_pPr().append(
            parse_xml(
                '<w:numPr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                f'  <w:ilvl w:val="{ilvl_val}"/>'
                '  <w:numId w:val="1"/>'
                "</w:numPr>"
            )
        )
    buf = BytesIO()
    doc.save(buf)

    monkeypatch.setattr(
        text_mod,
        "_build_docx_numbering_map",
        lambda _d: {("1", 0): "decimal", ("1", 1): "lowerLetter"},
    )
    extracted = text_mod.extract_text(buf.getvalue(), "docx")
    assert "1. First root" in extracted
    assert "  a. Nested child" in extracted
    assert "2. Second root" in extracted
