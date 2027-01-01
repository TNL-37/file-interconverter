"""PDF lazy rendering, conversion to DOCX with explicit modes, and page utilities."""

from __future__ import annotations

from collections.abc import Iterator
from io import BytesIO
import logging
import math
import os
import tempfile
from typing import Any

from pdf2docx import Converter as Pdf2DocxConverter
from PIL import Image
from pypdf import PdfReader, PdfWriter
import pypdfium2 as pdfium

from config import settings
from converters.office import (
    ConversionTimeoutError,
    ServiceBusyError,
    check_deadline,
    images_to_docx_iter,
    text_to_docx,
)
from converters.options import (
    add_conversion_warning,
    effective_render_scale,
    get_conversion_mode,
)
from validators import ValidationError

MIME_PDF = "application/pdf"
logger = logging.getLogger("file-interconverter")


def _safe_close(obj: Any) -> None:
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _estimate_page_pixels(page: Any, render_scale: float) -> int | None:
    get_size = getattr(page, "get_size", None)
    if not callable(get_size):
        return None
    try:
        size = get_size()
        if not isinstance(size, (tuple, list)) or len(size) != 2:
            return None
        est_w = max(1, int(math.ceil(float(size[0]) * render_scale)))
        est_h = max(1, int(math.ceil(float(size[1]) * render_scale)))
        return est_w * est_h
    except Exception:
        return None


def iter_pdf_pages(
    pdf_bytes: bytes,
    scale: float | None = None,
    *,
    max_pages: int | None = None,
    max_total_pixels: int | None = None,
) -> Iterator[Image.Image]:
    """Lazily render PDF pages one at a time enforcing page and pixel budgets."""
    render_scale = (
        scale
        if scale is not None
        else effective_render_scale(settings.pdf_render_scale)
    )
    page_limit = max_pages if max_pages is not None else settings.max_pdf_pages
    page_pixel_limit = settings.max_image_pixels
    total_pixel_limit = (
        max_total_pixels
        if max_total_pixels is not None
        else settings.max_rendered_pixels
    )

    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        page_count = len(pdf)
        if page_count > page_limit:
            raise ValidationError(
                f"PDF exceeds the {page_limit}-page limit.",
                code="TOO_MANY_PAGES",
            )

        total_pixels = 0
        for idx in range(page_count):
            check_deadline("PDF rendering timed out. Try fewer pages or fast mode.")
            page = pdf[idx]
            bitmap = None
            raw_pil = None
            try:
                est_pixels = _estimate_page_pixels(page, render_scale)
                if est_pixels is not None:
                    if est_pixels > page_pixel_limit:
                        raise ValidationError(
                            "Rendered PDF page exceeds image pixel safety limit. Try fast mode.",
                            code="VALIDATION_ERROR",
                        )
                    if total_pixels + est_pixels > total_pixel_limit:
                        raise ValidationError(
                            "Total rendered PDF pixels exceed budget. Try fewer pages or fast mode.",
                            code="VALIDATION_ERROR",
                        )

                bitmap = page.render(scale=render_scale)
                raw_pil = bitmap.to_pil()
                w, h = raw_pil.size
                if w < 1 or h < 1:
                    raise ValidationError(
                        "Rendered PDF page produced invalid dimensions.",
                        code="VALIDATION_ERROR",
                    )
                actual_pixels = w * h
                if actual_pixels > page_pixel_limit:
                    raise ValidationError(
                        "Rendered PDF page exceeds image pixel safety limit. Try fast mode.",
                        code="VALIDATION_ERROR",
                    )
                total_pixels += actual_pixels
                if total_pixels > total_pixel_limit:
                    raise ValidationError(
                        "Total rendered PDF pixels exceed budget. Try fewer pages or fast mode.",
                        code="VALIDATION_ERROR",
                    )
                # Copy to detach from native PDFium bitmap buffer before closing.
                detached = raw_pil.copy()
            finally:
                if raw_pil is not None and raw_pil is not locals().get("detached"):
                    _safe_close(raw_pil)
                if bitmap is not None:
                    _safe_close(bitmap)
                _safe_close(page)

            yield detached
    finally:
        _safe_close(pdf)


def render_pdf_pages(pdf_bytes: bytes, scale: float | None = None) -> list[Image.Image]:
    """Render PDF pages to PIL Images while enforcing page and pixel budgets."""
    return list(iter_pdf_pages(pdf_bytes, scale=scale))


def _convert_pdf_to_docx_structured(pdf_bytes: bytes) -> bytes:
    """Run pdf2docx inside an isolated temp directory with guaranteed close()."""
    with tempfile.TemporaryDirectory(prefix="fi_p2d_") as tmpdir:
        pdf_path = os.path.join(tmpdir, "input.pdf")
        docx_path = os.path.join(tmpdir, "output.docx")
        with open(pdf_path, "wb") as f:
            f.write(pdf_bytes)

        cv: Any = None
        try:
            cv = Pdf2DocxConverter(pdf_path)
            cv.convert(docx_path)
        finally:
            if cv is not None:
                _safe_close(cv)

        if not os.path.exists(docx_path):
            raise RuntimeError("pdf2docx did not produce an output file.")
        with open(docx_path, "rb") as f:
            data = f.read()
        if not data:
            raise RuntimeError("pdf2docx produced an empty output file.")
        return data


def _pdf_to_docx_image_only(pdf_bytes: bytes, *, scale: float) -> bytes:
    return images_to_docx_iter(
        iter_pdf_pages(pdf_bytes, scale=scale),
        owns_images=True,
    )


def pdf_to_docx(pdf_bytes: bytes, *, mode: str | None = None) -> bytes:
    """Convert PDF bytes to DOCX honoring explicit mode and emitting warnings."""
    active_mode = (mode or get_conversion_mode() or "standard").strip().lower()
    render_scale = effective_render_scale(settings.pdf_render_scale, mode=active_mode)
    check_deadline("PDF-to-DOCX conversion timed out. Try fewer pages or fast mode.")

    if active_mode == "layout":
        add_conversion_warning(
            "PDF_DOCX_IMAGE_ONLY",
            "Preserve Layout mode embeds each PDF page as an image (not editable text).",
            editable=False,
            fallback_used=False,
        )
        return _pdf_to_docx_image_only(pdf_bytes, scale=render_scale)

    if active_mode == "ocr":
        from converters.text import extract_text

        text = extract_text(pdf_bytes, "pdf")
        add_conversion_warning(
            "PDF_DOCX_OCR_TEXT",
            "OCR mode extracts editable text into DOCX; layout, tables, and graphics may be dropped.",
            editable=True,
            fallback_used=False,
        )
        return text_to_docx(text)

    try:
        return _convert_pdf_to_docx_structured(pdf_bytes)
    except (ConversionTimeoutError, ValidationError, ServiceBusyError):
        raise
    except Exception as exc:
        logger.warning(
            "pdf_to_docx_fallback",
            extra={"event": {"error_type": type(exc).__name__, "mode": active_mode}},
        )
        check_deadline("PDF-to-DOCX conversion timed out before fallback.")
        if active_mode == "editable":
            from converters.text import extract_text

            text = extract_text(pdf_bytes, "pdf")
            add_conversion_warning(
                "PDF_DOCX_TEXT_FALLBACK",
                "Structured conversion failed; extracted plain editable text (images and layout dropped).",
                editable=True,
                fallback_used=True,
            )
            return text_to_docx(text)

        add_conversion_warning(
            "PDF_DOCX_IMAGE_FALLBACK",
            "Structured PDF-to-DOCX conversion failed; output contains rasterized page images, not editable text.",
            editable=False,
            fallback_used=True,
        )
        return _pdf_to_docx_image_only(pdf_bytes, scale=render_scale)


def append_pdf_pages(writer: PdfWriter, pdf_bytes: bytes, current_pages: int) -> int:
    """Append pages from pdf_bytes to writer while enforcing the total page cap."""
    reader = PdfReader(BytesIO(pdf_bytes))
    new_total = current_pages + len(reader.pages)
    if new_total > settings.max_pdf_pages:
        raise ValidationError(
            f"Merged PDF exceeds the {settings.max_pdf_pages}-page limit.",
            code="TOO_MANY_PAGES",
        )
    for page in reader.pages:
        writer.add_page(page)
    return new_total


def strip_pdf_metadata(pdf_bytes: bytes) -> bytes:
    """Return a copy of pdf_bytes with Info dict and XMP metadata removed."""
    reader = PdfReader(BytesIO(pdf_bytes))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.add_metadata({})
    writer._root_object.pop("/Metadata", None)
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
