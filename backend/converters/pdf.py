"""PDF rendering, conversion to DOCX, and page-appending helpers."""

from __future__ import annotations

from io import BytesIO
import logging
import os
import tempfile

from pdf2docx import Converter as Pdf2DocxConverter
from PIL import Image
from pypdf import PdfReader, PdfWriter
import pypdfium2 as pdfium

from config import settings
from converters.office import images_to_docx
from converters.options import effective_render_scale
from validators import ValidationError

MIME_PDF = "application/pdf"
logger = logging.getLogger("file-interconverter")


def render_pdf_pages(pdf_bytes: bytes, scale: float | None = None) -> list[Image.Image]:
    """Render PDF pages to PIL Images while enforcing the configured page cap."""
    render_scale = (
        scale
        if scale is not None
        else effective_render_scale(settings.pdf_render_scale)
    )
    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        page_count = len(pdf)
        if page_count > settings.max_pdf_pages:
            raise ValidationError(
                f"PDF exceeds the {settings.max_pdf_pages}-page limit."
            )
        return [pdf[i].render(scale=render_scale).to_pil() for i in range(page_count)]
    finally:
        pdf.close()


def pdf_to_docx(pdf_bytes: bytes) -> bytes:
    """Convert PDF bytes to DOCX using pdf2docx, falling back to page images."""
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = os.path.join(tmpdir, "input.pdf")
            docx_path = os.path.join(tmpdir, "output.docx")
            with open(pdf_path, "wb") as f:
                f.write(pdf_bytes)

            cv = Pdf2DocxConverter(pdf_path)
            cv.convert(docx_path)
            cv.close()

            with open(docx_path, "rb") as f:
                return f.read()
    except Exception as exc:
        logger.warning(
            "pdf_to_docx_fallback",
            extra={"event": {"error_type": type(exc).__name__}},
        )
        return images_to_docx(
            render_pdf_pages(pdf_bytes, scale=settings.pdf_render_scale)
        )


def append_pdf_pages(writer: PdfWriter, pdf_bytes: bytes, current_pages: int) -> int:
    """Append pages from pdf_bytes to writer while enforcing the total page cap."""
    reader = PdfReader(BytesIO(pdf_bytes))
    new_total = current_pages + len(reader.pages)
    if new_total > settings.max_pdf_pages:
        raise ValidationError(
            f"Merged PDF exceeds the {settings.max_pdf_pages}-page limit."
        )
    for page in reader.pages:
        writer.add_page(page)
    return new_total


def strip_pdf_metadata(pdf_bytes: bytes) -> bytes:
    """Return a copy of pdf_bytes with document info metadata removed."""
    reader = PdfReader(BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_metadata({})
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def rotate_pdf_pages(pdf_bytes: bytes, degrees: int) -> bytes:
    """Rotate all pages in pdf_bytes clockwise by degrees (90, 180, or 270)."""
    reader = PdfReader(BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        page.rotate(degrees)
        writer.add_page(page)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()
