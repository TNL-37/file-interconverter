"""Text extraction (including OCR fallback) and text-to-PDF rendering."""

from __future__ import annotations

from io import BytesIO
import os
import textwrap

from docx import Document
from PIL import Image
from pptx import Presentation
from pypdf import PdfReader
import pytesseract
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from converters.pdf import render_pdf_pages
from validators import ValidationError

MIME_TXT = "text/plain; charset=utf-8"


def register_unicode_font() -> str:
    """Register DejaVuSans (or Arial on Windows) if available; fallback to Helvetica."""
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            font_name = "AppUnicode"
            if font_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(font_name, path))
            return font_name
    return "Helvetica"


def text_to_pdf(text: str) -> BytesIO:
    """Render plain text into a paginated PDF using a Unicode-capable font."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    _, height = letter
    font_name = register_unicode_font()
    c.setFont(font_name, 10)
    y = height - 50

    for line in text.expandtabs(4).splitlines():
        wrapped = textwrap.wrap(line, width=88, break_long_words=True) or [""]
        for wline in wrapped:
            if y < 50:
                c.showPage()
                c.setFont(font_name, 10)
                y = height - 50
            c.drawString(50, y, wline)
            y -= 15

    c.save()
    buf.seek(0)
    return buf


def extract_text(file_bytes: bytes, ext: str) -> str:
    """Extract text from TXT, PDF (with OCR fallback), DOCX, PPTX, or images."""
    stream = BytesIO(file_bytes)
    if ext == "txt":
        return file_bytes.decode("utf-8", errors="replace")
    if ext in ("png", "jpeg"):
        with Image.open(stream) as img:
            return pytesseract.image_to_string(img)
    if ext == "pdf":
        reader = PdfReader(stream)
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
        if not text:
            images = render_pdf_pages(file_bytes, scale=2.0)
            text = "\n\n".join(pytesseract.image_to_string(img) for img in images)
        return text
    if ext == "docx":
        doc = Document(stream)
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    if ext == "pptx":
        prs = Presentation(stream)
        parts = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame and shape.text_frame.text.strip():
                    parts.append(shape.text_frame.text.strip())
                elif shape.has_table:
                    for row in shape.table.rows:
                        cells = [c.text.strip() for c in row.cells if c.text.strip()]
                        if cells:
                            parts.append(" | ".join(cells))
        return "\n".join(parts)
    raise ValidationError(f"Unsupported text source format: {ext}")
