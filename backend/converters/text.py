"""Text extraction (including OCR fallback) and text-to-PDF rendering."""

from __future__ import annotations

from io import BytesIO
import os
import threading
from typing import Any

from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph
from pptx import Presentation
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pypdf import PdfReader
import pytesseract
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from converters.image import load_oriented_image
from converters.office import check_deadline
from converters.options import (
    add_conversion_warning,
    effective_render_scale,
    get_conversion_mode,
    get_ocr_auto_orient,
    get_ocr_lang,
    get_ocr_preprocess,
)
from config import settings
from converters.pdf import iter_pdf_pages, render_pdf_pages

from validators import ValidationError

_ORIG_RENDER_PDF_PAGES = render_pdf_pages

MIME_TXT = "text/plain; charset=utf-8"

_UNICODE_FONT_NAME = "AppUnicode"
_DEVANAGARI_FONT_NAME = "AppDevanagari"
_UNICODE_CANDIDATES: tuple[str, ...] = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "C:/Windows/Fonts/arial.ttf",
)
_DEVANAGARI_CANDIDATES: tuple[tuple[str, int | None], ...] = (
    ("/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf", None),
    ("/usr/share/fonts/truetype/lohit-devanagari/Lohit-Devanagari.ttf", None),
    ("/usr/share/fonts/truetype/deva/Lohit-Devanagari.ttf", None),
    ("/usr/share/fonts/truetype/freefont/FreeSans.ttf", None),
    ("C:/Windows/Fonts/Nirmala.ttf", None),
    ("C:/Windows/Fonts/Nirmala.ttc", 0),
    ("C:/Windows/Fonts/mangal.ttf", None),
)
_MAX_PPTX_GROUP_DEPTH = 10
_FONT_LOCK = threading.Lock()
_FONT_CACHE: dict[tuple[str, tuple[object, ...]], str | None] = {}


def reset_font_cache() -> None:
    """Clear cached font-resolution results (intended for tests)."""
    with _FONT_LOCK:
        _FONT_CACHE.clear()


def _localname(tag: object) -> str:
    """Return the unqualified XML local name for an Element tag."""
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _is_devanagari(ch: str) -> bool:
    """Return True if a character lies within Unicode Devanagari blocks."""
    cp = ord(ch)
    return 0x0900 <= cp <= 0x097F or 0x1CD0 <= cp <= 0x1CFF or 0xA8E0 <= cp <= 0xA8FF


def contains_devanagari(text: str) -> bool:
    """Return True if text contains any Devanagari codepoint."""
    return any(_is_devanagari(ch) for ch in text)


def register_unicode_font() -> str:
    """Register DejaVuSans/LiberationSans (or Arial on Windows); else Helvetica."""
    key = ("unicode", tuple(_UNICODE_CANDIDATES))
    with _FONT_LOCK:
        if key in _FONT_CACHE:
            cached = _FONT_CACHE[key]
            if cached == "Helvetica" or cached in pdfmetrics.getRegisteredFontNames():
                return str(cached)
        if _UNICODE_FONT_NAME in pdfmetrics.getRegisteredFontNames():
            _FONT_CACHE[key] = _UNICODE_FONT_NAME
            return _UNICODE_FONT_NAME
        for path in _UNICODE_CANDIDATES:
            if os.path.exists(path):
                try:
                    pdfmetrics.registerFont(TTFont(_UNICODE_FONT_NAME, path))
                    _FONT_CACHE[key] = _UNICODE_FONT_NAME
                    return _UNICODE_FONT_NAME
                except Exception:
                    continue
        _FONT_CACHE[key] = "Helvetica"
        return "Helvetica"


def register_devanagari_font() -> str | None:
    """Register a Devanagari-capable TTF/TTC font when available on disk."""
    key = ("devanagari", tuple(_DEVANAGARI_CANDIDATES))
    with _FONT_LOCK:
        if key in _FONT_CACHE:
            cached = _FONT_CACHE[key]
            if cached is None or cached in pdfmetrics.getRegisteredFontNames():
                return cached
        if _DEVANAGARI_FONT_NAME in pdfmetrics.getRegisteredFontNames():
            _FONT_CACHE[key] = _DEVANAGARI_FONT_NAME
            return _DEVANAGARI_FONT_NAME
        for path, subfont_index in _DEVANAGARI_CANDIDATES:
            if not os.path.exists(path):
                continue
            try:
                if subfont_index is not None:
                    font = TTFont(
                        _DEVANAGARI_FONT_NAME, path, subfontIndex=subfont_index
                    )
                else:
                    font = TTFont(_DEVANAGARI_FONT_NAME, path)
                pdfmetrics.registerFont(font)
                _FONT_CACHE[key] = _DEVANAGARI_FONT_NAME
                return _DEVANAGARI_FONT_NAME
            except Exception:
                continue
        _FONT_CACHE[key] = None
        return None


def split_font_runs(
    text: str,
    unicode_font: str,
    deva_font: str | None,
) -> list[tuple[str, str]]:
    """Split text into contiguous font runs for Latin/Unicode vs Devanagari."""
    if not text:
        return [("", unicode_font)]
    if not deva_font or not contains_devanagari(text):
        return [(text, unicode_font)]

    runs: list[tuple[str, str]] = []
    current_font: str | None = None
    buf: list[str] = []

    for ch in text:
        if ch.isspace() and current_font is not None:
            buf.append(ch)
            continue
        target_font = deva_font if _is_devanagari(ch) else unicode_font
        if current_font is None:
            current_font = target_font
            buf.append(ch)
        elif target_font == current_font:
            buf.append(ch)
        else:
            runs.append(("".join(buf), current_font))
            current_font = target_font
            buf = [ch]

    if buf and current_font is not None:
        runs.append(("".join(buf), current_font))
    return runs


def _measure_line_width(
    text: str,
    unicode_font: str,
    deva_font: str | None,
    font_size: float,
) -> float:
    """Measure rendered width of mixed-script text using ReportLab font metrics."""
    return sum(
        pdfmetrics.stringWidth(seg, font, font_size)
        for seg, font in split_font_runs(text, unicode_font, deva_font)
    )


def _break_long_word(
    word: str,
    max_width: float,
    unicode_font: str,
    deva_font: str | None,
    font_size: float,
) -> list[str]:
    """Split a single token that exceeds max_width along character boundaries."""
    chunks: list[str] = []
    current = ""
    for ch in word:
        candidate = current + ch
        if (
            current
            and _measure_line_width(candidate, unicode_font, deva_font, font_size)
            > max_width
        ):
            chunks.append(current)
            current = ch
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


def wrap_line_to_width(
    line: str,
    max_width: float,
    unicode_font: str,
    deva_font: str | None = None,
    font_size: float = 10.0,
) -> list[str]:
    """Wrap one line to fit within max_width using exact ReportLab stringWidth."""
    if not line.strip():
        return [""]
    words = line.split(" ")
    wrapped: list[str] = []
    current = ""

    for word in words:
        if (
            _measure_line_width(word, unicode_font, deva_font, font_size) > max_width
            and word
        ):
            if current:
                wrapped.append(current)
                current = ""
            parts = _break_long_word(
                word, max_width, unicode_font, deva_font, font_size
            )
            wrapped.extend(parts[:-1])
            current = parts[-1]
            continue

        candidate = word if not current else f"{current} {word}"
        if (
            current
            and _measure_line_width(candidate, unicode_font, deva_font, font_size)
            > max_width
        ):
            wrapped.append(current)
            current = word
        else:
            current = candidate

    if current or not wrapped:
        wrapped.append(current)
    return wrapped


def text_to_pdf(text: str) -> BytesIO:
    """Render plain text into a paginated PDF using metric-based wrapping."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    page_w, page_h = letter
    margin_x = 50.0
    margin_y = 50.0
    font_size = 10.0
    line_height = 15.0
    usable_width = page_w - 2 * margin_x

    unicode_font = register_unicode_font()
    deva_font = register_devanagari_font() if contains_devanagari(text) else None
    y = page_h - margin_y

    for line in text.expandtabs(4).splitlines():
        wrapped = wrap_line_to_width(
            line,
            usable_width,
            unicode_font,
            deva_font=deva_font,
            font_size=font_size,
        )
        for wline in wrapped:
            if y < margin_y:
                c.showPage()
                y = page_h - margin_y
            x = margin_x
            for seg, font_name in split_font_runs(wline, unicode_font, deva_font):
                if seg:
                    c.setFont(font_name, font_size)
                    c.drawString(x, y, seg)
                    x += pdfmetrics.stringWidth(seg, font_name, font_size)
            y -= line_height

    c.save()
    buf.seek(0)
    return buf


def _build_docx_numbering_map(doc: Any) -> dict[tuple[str, int], str]:
    """Build a (numId, ilvl) -> numFmt lookup from word/numbering.xml if present."""
    try:
        numbering_part = doc.part.numbering_part
        root = numbering_part.element
    except Exception:
        return {}

    abstract_fmts: dict[tuple[str, int], str] = {}
    for abs_num in root.findall(qn("w:abstractNum")):
        abs_id = abs_num.get(qn("w:abstractNumId"))
        if abs_id is None:
            continue
        for lvl in abs_num.findall(qn("w:lvl")):
            ilvl_raw = lvl.get(qn("w:ilvl"), "0")
            try:
                ilvl = int(ilvl_raw)
            except ValueError:
                ilvl = 0
            fmt_el = lvl.find(qn("w:numFmt"))
            if fmt_el is not None:
                val = fmt_el.get(qn("w:val"))
                if val:
                    abstract_fmts[(abs_id, ilvl)] = val

    result: dict[tuple[str, int], str] = {}
    for num in root.findall(qn("w:num")):
        num_id = num.get(qn("w:numId"))
        abs_ref = num.find(qn("w:abstractNumId"))
        if num_id is None or abs_ref is None:
            continue
        abs_id = abs_ref.get(qn("w:val"))
        if abs_id is None:
            continue
        for (ref_abs, ilvl), num_fmt in abstract_fmts.items():
            if ref_abs == abs_id:
                result[(num_id, ilvl)] = num_fmt
    return result


def _int_to_alpha(n: int, upper: bool = False) -> str:
    """Convert a 1-based counter to spreadsheet-style alphabetic markers."""
    chars: list[str] = []
    num = max(1, n)
    while num > 0:
        num, rem = divmod(num - 1, 26)
        base = ord("A") if upper else ord("a")
        chars.append(chr(base + rem))
    return "".join(reversed(chars))


def _format_ordered_marker(count: int, num_fmt: str) -> str:
    """Format an ordered list counter according to Word numFmt."""
    if num_fmt == "lowerLetter":
        return f"{_int_to_alpha(count, upper=False)}. "
    if num_fmt == "upperLetter":
        return f"{_int_to_alpha(count, upper=True)}. "
    return f"{count}. "


def _format_docx_paragraph(
    para: Paragraph,
    numbering_map: dict[tuple[str, int], str],
    counters: dict[tuple[str, int], int],
) -> str:
    """Return paragraph text prefixed with bullet or ordered list markers if present."""
    text = para.text.strip()
    if not text:
        return ""

    p_el = para._p
    p_pr = p_el.find(qn("w:pPr"))
    num_pr = p_pr.find(qn("w:numPr")) if p_pr is not None else None
    if num_pr is not None:
        num_id_el = num_pr.find(qn("w:numId"))
        ilvl_el = num_pr.find(qn("w:ilvl"))
        num_id = num_id_el.get(qn("w:val")) if num_id_el is not None else None
        try:
            ilvl = int(ilvl_el.get(qn("w:val"), "0")) if ilvl_el is not None else 0
        except ValueError:
            ilvl = 0
        indent = "  " * max(0, ilvl)
        if num_id and num_id != "0":
            num_fmt = numbering_map.get((num_id, ilvl), "bullet")
            if num_fmt in (
                "decimal",
                "lowerLetter",
                "upperLetter",
                "lowerRoman",
                "upperRoman",
            ):
                for key in list(counters.keys()):
                    if key[0] == num_id and key[1] > ilvl:
                        del counters[key]
                counter_key = (num_id, ilvl)
                counters[counter_key] = counters.get(counter_key, 0) + 1
                return f"{indent}{_format_ordered_marker(counters[counter_key], num_fmt)}{text}"
        return f"{indent}• {text}"

    style_name = (para.style.name or "").lower() if para.style is not None else ""
    if "list bullet" in style_name:
        return f"• {text}"
    if "list number" in style_name:
        key = ("__style_number__", 0)
        counters[key] = counters.get(key, 0) + 1
        return f"{counters[key]}. {text}"
    return text


def _is_inside_mc_fallback(el: Any) -> bool:
    """Return True if an XML node sits inside an OOXML mc:Fallback branch."""
    parent = el.getparent()
    while parent is not None:
        if _localname(parent.tag) == "Fallback":
            return True
        parent = parent.getparent()
    return False


def _extract_txbx_paragraphs(root_el: Any, seen: set[str]) -> list[str]:
    """Extract text from w:txbxContent text boxes while skipping mc:Fallback copies."""
    lines: list[str] = []
    for node in root_el.iter():
        if _localname(node.tag) != "txbxContent":
            continue
        if _is_inside_mc_fallback(node):
            continue
        box_lines: list[str] = []
        for p_node in node.iter():
            if _localname(p_node.tag) != "p":
                continue
            pieces: list[str] = []
            for child in p_node.iter():
                lname = _localname(child.tag)
                if lname == "t" and child.text:
                    pieces.append(child.text)
                elif lname == "tab":
                    pieces.append("\t")
                elif lname in ("br", "cr"):
                    pieces.append("\n")
            joined = "".join(pieces).strip()
            if joined:
                box_lines.append(joined)
        block = "\n".join(box_lines).strip()
        if block and block not in seen:
            seen.add(block)
            lines.append(block)
    return lines


def _extract_table_lines(table: Table) -> list[str]:
    """Extract non-empty rows from a python-docx Table."""
    rows: list[str] = []
    for row in table.rows:
        cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
        if cells:
            rows.append(" | ".join(cells))
    return rows


def _extract_docx_container(
    container: Any,
    numbering_map: dict[tuple[str, int], str],
    counters: dict[tuple[str, int], int],
    seen_txbx: set[str],
) -> list[str]:
    """Extract paragraphs, tables, and text boxes from a DOCX body/header/footer."""
    parts: list[str] = []
    for para in container.paragraphs:
        formatted = _format_docx_paragraph(para, numbering_map, counters)
        if formatted:
            parts.append(formatted)
    for table in container.tables:
        parts.extend(_extract_table_lines(table))
    container_el = getattr(container, "_element", None)
    if container_el is not None:
        parts.extend(_extract_txbx_paragraphs(container_el, seen_txbx))
    return parts


def _extract_docx_text(stream: BytesIO) -> str:
    """Extract headers, body (paragraphs/tables/text boxes/lists), and footers."""
    doc = Document(stream)
    numbering_map = _build_docx_numbering_map(doc)
    counters: dict[tuple[str, int], int] = {}
    seen_txbx: set[str] = set()
    seen_headers: set[str] = set()
    seen_footers: set[str] = set()

    header_parts: list[str] = []
    footer_parts: list[str] = []
    for sec_idx, section in enumerate(doc.sections):
        for attr in ("header", "first_page_header", "even_page_header"):
            hf = getattr(section, attr, None)
            if hf is None or (sec_idx > 0 and hf.is_linked_to_previous):
                continue
            block = "\n".join(
                _extract_docx_container(hf, numbering_map, {}, seen_txbx)
            ).strip()
            if block and block not in seen_headers:
                seen_headers.add(block)
                header_parts.append(block)
        for attr in ("footer", "first_page_footer", "even_page_footer"):
            hf = getattr(section, attr, None)
            if hf is None or (sec_idx > 0 and hf.is_linked_to_previous):
                continue
            block = "\n".join(
                _extract_docx_container(hf, numbering_map, {}, seen_txbx)
            ).strip()
            if block and block not in seen_footers:
                seen_footers.add(block)
                footer_parts.append(block)

    body_parts: list[str] = []
    body = doc.element.body
    for child in body:
        lname = _localname(child.tag)
        if lname == "p":
            formatted = _format_docx_paragraph(
                Paragraph(child, doc), numbering_map, counters
            )
            if formatted:
                body_parts.append(formatted)
        elif lname == "tbl":
            body_parts.extend(_extract_table_lines(Table(child, doc)))
    body_parts.extend(_extract_txbx_paragraphs(body, seen_txbx))

    return "\n".join(header_parts + body_parts + footer_parts)


def _extract_pptx_shape_lines(
    shape: Any,
    parts: list[str],
    depth: int = 0,
) -> None:
    """Recursively extract text frames and tables from PPTX shapes and groups."""
    if depth > _MAX_PPTX_GROUP_DEPTH:
        return
    if getattr(shape, "shape_type", None) == MSO_SHAPE_TYPE.GROUP:
        for child in getattr(shape, "shapes", ()):
            _extract_pptx_shape_lines(child, parts, depth + 1)
        return
    if getattr(shape, "has_text_frame", False) and shape.text_frame.text.strip():
        parts.append(shape.text_frame.text.strip())
    elif getattr(shape, "has_table", False):
        for row in shape.table.rows:
            cells = [c.text.strip() for c in row.cells if c.text.strip()]
            if cells:
                parts.append(" | ".join(cells))


def _extract_pptx_text(stream: BytesIO) -> str:
    """Extract text frames, tables, grouped shapes, and speaker notes from PPTX."""
    prs = Presentation(stream)
    parts: list[str] = []
    for slide in prs.slides:
        for shape in slide.shapes:
            _extract_pptx_shape_lines(shape, parts)
        if getattr(slide, "has_notes_slide", False):
            notes_frame = getattr(slide.notes_slide, "notes_text_frame", None)
            if notes_frame is not None and notes_frame.text.strip():
                parts.append(f"[Notes] {notes_frame.text.strip()}")
    return "\n".join(parts)


def _ocr_pdf_pages(file_bytes: bytes, lang: str) -> str:
    from converters.ocr import (
        auto_orient_image_with_osd,
        check_ocr_language_availability,
        preprocess_image_for_ocr,
    )

    scale = effective_render_scale(settings.pdf_render_scale, mode="ocr")
    do_pre = get_ocr_preprocess()
    do_orient = get_ocr_auto_orient()
    check_ocr_language_availability(lang)
    page_iter = (
        iter(render_pdf_pages(file_bytes, scale=scale))
        if render_pdf_pages is not _ORIG_RENDER_PDF_PAGES
        else iter_pdf_pages(file_bytes, scale=scale)
    )
    chunks: list[str] = []
    for img in page_iter:
        working = img
        extras: list[Any] = []
        try:
            check_deadline("OCR timed out. Try fewer pages or fast mode.")
            if do_orient:
                oriented, _ = auto_orient_image_with_osd(working)
                if oriented is not working:
                    extras.append(oriented)
                    working = oriented
            if do_pre:
                pre = preprocess_image_for_ocr(working)
                extras.append(pre)
                working = pre
            chunks.append(pytesseract.image_to_string(working, lang=lang))
        finally:
            for extra in reversed(extras):
                close_fn = getattr(extra, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
            close_fn = getattr(img, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
    return "\n\n".join(chunks)


def extract_text(file_bytes: bytes, ext: str) -> str:
    """Extract text from TXT, PDF (with OCR fallback), DOCX, PPTX, or images."""
    stream = BytesIO(file_bytes)
    if ext == "txt":
        return file_bytes.decode("utf-8", errors="replace")
    if ext in ("png", "jpeg", "webp", "avif", "bmp", "tiff", "heic", "heif"):
        from converters.ocr import (
            auto_orient_image_with_osd,
            check_ocr_language_availability,
            preprocess_image_for_ocr,
        )

        img = load_oriented_image(file_bytes)
        working = img
        extras: list[Any] = []
        try:
            if get_ocr_auto_orient():
                oriented, _ = auto_orient_image_with_osd(working)
                if oriented is not working:
                    extras.append(oriented)
                    working = oriented
            if get_ocr_preprocess():
                pre = preprocess_image_for_ocr(working)
                extras.append(pre)
                working = pre
            lang = get_ocr_lang()
            check_ocr_language_availability(lang)
            return pytesseract.image_to_string(working, lang=lang)
        finally:
            for extra in reversed(extras):
                close_fn = getattr(extra, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
            close_fn = getattr(img, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
    if ext in ("md", "csv"):
        return file_bytes.decode("utf-8-sig", errors="replace")
    if ext == "pdf":
        force_ocr = get_conversion_mode() == "ocr"
        if force_ocr:
            add_conversion_warning(
                "PDF_TXT_OCR_MODE",
                "OCR mode ran on rendered PDF pages; accuracy depends on scan clarity.",
                editable=True,
                fallback_used=False,
            )
            return _ocr_pdf_pages(file_bytes, get_ocr_lang())
        reader = PdfReader(stream)
        page_texts: list[str] = []
        for page in reader.pages:
            check_deadline("PDF text extraction timed out.")
            page_texts.append(page.extract_text() or "")
        text = "\n".join(page_texts).strip()
        if not text:
            add_conversion_warning(
                "PDF_TXT_OCR_FALLBACK",
                "No embedded text found; fell back to OCR on rendered PDF pages.",
                editable=True,
                fallback_used=True,
            )
            text = _ocr_pdf_pages(file_bytes, get_ocr_lang())
        return text
    if ext == "docx":
        return _extract_docx_text(stream)
    if ext == "pptx":
        return _extract_pptx_text(stream)
    raise ValidationError(f"Unsupported text source format: {ext}")
