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
import base64
import json
import zipfile
from converters.options import (
    add_conversion_warning,
    effective_render_scale,
    get_conversion_mode,
    parse_page_range,
    validate_compress_level,
    validate_image_quality,
)
from utilities.filenames import RESERVED_ZIP_NAMES, unique_filename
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


_COMPRESS_PRESETS: dict[str, tuple[int, int, int | None]] = {
    # level -> (jpeg_quality, zlib_level, max_image_dim_or_None)
    "low": (85, 6, None),
    "balanced": (60, 9, 1600),
    "high": (35, 9, 1200),
}
_ALLOWED_ORGANIZE_ROTATIONS: frozenset[int] = frozenset({0, 90, 180, 270})


def compress_pdf(
    pdf_bytes: bytes,
    *,
    level: str = "balanced",
    image_quality: int | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Compress PDF streams and embedded images while preserving searchable text."""
    validated_level = validate_compress_level(level)
    preset_q, zlib_level, max_img_dim = _COMPRESS_PRESETS[validated_level]
    effective_q = (
        validate_image_quality(str(image_quality))
        if image_quality is not None
        else preset_q
    )
    assert effective_q is not None

    original_size = len(pdf_bytes)
    reader = PdfReader(BytesIO(pdf_bytes))
    if len(reader.pages) > settings.max_pdf_pages:
        raise ValidationError(
            f"PDF exceeds the {settings.max_pdf_pages}-page limit.",
            code="TOO_MANY_PAGES",
        )

    writer = PdfWriter()
    writer.clone_document_from_reader(reader)
    images_recompressed = 0

    for page in writer.pages:
        check_deadline("PDF compression timed out. Try a smaller file.")
        try:
            page_images = list(page.images)
        except Exception:
            page_images = []

        for img_file in page_images:
            try:
                pil_img = img_file.image
                if pil_img is None:
                    continue
                working = (
                    pil_img.convert("RGB")
                    if pil_img.mode not in ("RGB", "L")
                    else pil_img.copy()
                )
                try:
                    if max_img_dim is not None:
                        w, h = working.size
                        if max(w, h) > max_img_dim:
                            working.thumbnail(
                                (max_img_dim, max_img_dim),
                                Image.Resampling.LANCZOS,
                            )
                    img_file.replace(working, quality=effective_q)
                    images_recompressed += 1
                finally:
                    _safe_close(working)
            except Exception:
                continue

        try:
            page.compress_content_streams(level=zlib_level)
        except Exception:
            pass

    try:
        writer.compress_identical_objects(
            remove_duplicates=True, remove_unreferenced=True
        )
    except Exception:
        pass

    out = BytesIO()
    writer.write(out)
    attempted_bytes = out.getvalue()
    attempted_size = len(attempted_bytes)

    if attempted_size >= original_size:
        add_conversion_warning(
            "PDF_COMPRESS_NO_REDUCTION",
            f"Compression did not reduce size (attempted {attempted_size:,} bytes vs "
            f"original {original_size:,} bytes); returned the original PDF.",
            editable=True,
            fallback_used=False,
        )
        return pdf_bytes, {
            "level": validated_level,
            "quality": effective_q,
            "original_size": original_size,
            "compressed_size": original_size,
            "attempted_size": attempted_size,
            "reduction_pct": 0.0,
            "size_increased": True,
            "images_recompressed": images_recompressed,
            "page_count": len(reader.pages),
        }

    reduction_pct = round(
        ((original_size - attempted_size) / max(1, original_size)) * 100.0, 2
    )
    return attempted_bytes, {
        "level": validated_level,
        "quality": effective_q,
        "original_size": original_size,
        "compressed_size": attempted_size,
        "attempted_size": attempted_size,
        "reduction_pct": reduction_pct,
        "size_increased": False,
        "images_recompressed": images_recompressed,
        "page_count": len(reader.pages),
    }


def _format_page_label(pages_1based: list[int]) -> str:
    if len(pages_1based) == 1:
        return f"p{pages_1based[0]}"
    if pages_1based == list(range(pages_1based[0], pages_1based[-1] + 1)):
        return f"p{pages_1based[0]}-{pages_1based[-1]}"
    return f"p{pages_1based[0]}_{pages_1based[-1]}_{len(pages_1based)}pg"


def split_pdf(
    pdf_bytes: bytes,
    base_name: str,
    *,
    mode: str = "each",
    page_range: str | None = None,
    split_every: int | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Split a PDF into individual pages, custom ranges, or N-page chunks inside a ZIP."""
    reader = PdfReader(BytesIO(pdf_bytes))
    total_pages = len(reader.pages)
    if total_pages > settings.max_pdf_pages:
        raise ValidationError(
            f"PDF exceeds the {settings.max_pdf_pages}-page limit.",
            code="TOO_MANY_PAGES",
        )
    if total_pages == 0:
        raise ValidationError("PDF contains no pages.", code="CONTENT_MISMATCH")

    norm_mode = (mode or "each").strip().lower()
    groups: list[list[int]] = []

    if norm_mode == "each":
        groups = [[idx] for idx in range(total_pages)]
    elif norm_mode == "every_n":
        if (
            split_every is None
            or split_every < 1
            or split_every > settings.max_pdf_pages
        ):
            raise ValidationError(
                f"split_every must be an integer between 1 and {settings.max_pdf_pages}.",
                code="VALIDATION_ERROR",
            )
        groups = [
            list(range(start, min(total_pages, start + split_every)))
            for start in range(0, total_pages, split_every)
        ]
    elif norm_mode == "range":
        if not page_range or not page_range.strip():
            raise ValidationError(
                "Provide page ranges like '1-2; 3-4; 5' or '1-3, 5' when splitting by range.",
                code="VALIDATION_ERROR",
            )
        raw_groups = [g.strip() for g in page_range.split(";") if g.strip()]
        if not raw_groups:
            raise ValidationError(
                "No valid page range groups provided.",
                code="VALIDATION_ERROR",
            )
        if len(raw_groups) > settings.max_pdf_pages:
            raise ValidationError(
                f"Too many split range groups (max {settings.max_pdf_pages}).",
                code="VALIDATION_ERROR",
            )
        for rg in raw_groups:
            parsed = parse_page_range(rg, total_pages)
            if not parsed:
                raise ValidationError(
                    "Empty page range group provided.",
                    code="VALIDATION_ERROR",
                )
            groups.append(parsed)
    else:
        raise ValidationError(
            "Unsupported split mode. Allowed values: each, range, every_n.",
            code="VALIDATION_ERROR",
        )

    used_names: set[str] = {name.casefold() for name in RESERVED_ZIP_NAMES}
    parts_manifest: list[dict[str, Any]] = []

    spool = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)
    try:
        with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as zf:
            for part_idx, zero_indices in enumerate(groups, 1):
                check_deadline("PDF split timed out.")
                writer = PdfWriter()
                for page_idx in zero_indices:
                    writer.add_page(reader.pages[page_idx])
                part_buf = BytesIO()
                writer.write(part_buf)
                part_bytes = part_buf.getvalue()

                pages_1based = [i + 1 for i in zero_indices]
                label = _format_page_label(pages_1based)
                candidate = (
                    f"{base_name}_page_{pages_1based[0]:02d}.pdf"
                    if norm_mode == "each"
                    else f"{base_name}_part_{part_idx:02d}_{label}.pdf"
                )
                entry_name = unique_filename(
                    candidate,
                    used_names,
                    fallback=f"part_{part_idx}.pdf",
                    reserved=RESERVED_ZIP_NAMES,
                    allow_unicode=True,
                )
                zf.writestr(entry_name, part_bytes)
                parts_manifest.append(
                    {
                        "part": part_idx,
                        "filename": entry_name,
                        "pages": pages_1based,
                        "page_count": len(pages_1based),
                        "size_bytes": len(part_bytes),
                    }
                )

            manifest = {
                "mode": norm_mode,
                "total_source_pages": total_pages,
                "part_count": len(parts_manifest),
                "parts": parts_manifest,
            }
            zf.writestr("manifest.json", json.dumps(manifest, indent=2).encode("utf-8"))

        spool.seek(0)
        return spool.read(), manifest
    finally:
        spool.close()


def inspect_pdf_pages(
    pdf_bytes: bytes,
    *,
    include_thumbnails: bool = True,
    thumb_scale: float = 0.25,
) -> dict[str, Any]:
    """Return PDF page metadata and bounded PNG data-URI thumbnails for previews."""
    safe_scale = max(0.1, min(0.5, float(thumb_scale)))
    reader = PdfReader(BytesIO(pdf_bytes))
    page_count = len(reader.pages)
    if page_count > settings.max_pdf_pages:
        raise ValidationError(
            f"PDF exceeds the {settings.max_pdf_pages}-page limit.",
            code="TOO_MANY_PAGES",
        )

    pages_info: list[dict[str, Any]] = []
    for idx, page in enumerate(reader.pages, 1):
        box = page.mediabox
        pages_info.append(
            {
                "page": idx,
                "width": round(float(box.width), 1),
                "height": round(float(box.height), 1),
                "rotation": int(page.get("/Rotate", 0) or 0) % 360,
                "thumbnail": None,
            }
        )

    if include_thumbnails and page_count > 0:
        for idx, thumb_img in enumerate(iter_pdf_pages(pdf_bytes, scale=safe_scale)):
            try:
                thumb_img.thumbnail((220, 280), Image.Resampling.LANCZOS)
                buf = BytesIO()
                thumb_img.save(buf, format="PNG", optimize=True)
                encoded = base64.b64encode(buf.getvalue()).decode("ascii")
                pages_info[idx]["thumbnail"] = f"data:image/png;base64,{encoded}"
            finally:
                _safe_close(thumb_img)

    return {
        "page_count": page_count,
        "pages": pages_info,
    }


def organize_pdf(
    pdf_bytes: bytes,
    operations: list[dict[str, Any]],
) -> bytes:
    """Reorder, rotate, remove, or duplicate PDF pages without mutating input bytes."""
    if not isinstance(operations, list) or not operations:
        raise ValidationError(
            "Provide a non-empty list of page operations.",
            code="VALIDATION_ERROR",
        )
    if len(operations) > settings.max_pdf_pages:
        raise ValidationError(
            f"Organized PDF exceeds the {settings.max_pdf_pages}-page limit.",
            code="TOO_MANY_PAGES",
        )

    base_reader = PdfReader(BytesIO(pdf_bytes))
    total_pages = len(base_reader.pages)
    if total_pages > settings.max_pdf_pages:
        raise ValidationError(
            f"PDF exceeds the {settings.max_pdf_pages}-page limit.",
            code="TOO_MANY_PAGES",
        )

    writer = PdfWriter()
    used_indices: set[int] = set()
    for op in operations:
        if not isinstance(op, dict):
            raise ValidationError(
                "Each page operation must be a JSON object with 'page' and optional 'rotate'.",
                code="VALIDATION_ERROR",
            )
        raw_page = op.get("page")
        if not isinstance(raw_page, int) or isinstance(raw_page, bool):
            raise ValidationError(
                "Operation 'page' must be a 1-based integer.",
                code="VALIDATION_ERROR",
            )
        if raw_page < 1 or raw_page > total_pages:
            raise ValidationError(
                f"Page number {raw_page} is out of range (1..{total_pages}).",
                code="VALIDATION_ERROR",
            )
        raw_rotate = op.get("rotate", 0)
        if not isinstance(raw_rotate, int) or isinstance(raw_rotate, bool):
            raise ValidationError(
                "Operation 'rotate' must be 0, 90, 180, or 270.",
                code="VALIDATION_ERROR",
            )
        if raw_rotate not in _ALLOWED_ORGANIZE_ROTATIONS:
            raise ValidationError(
                "Operation 'rotate' must be 0, 90, 180, or 270.",
                code="VALIDATION_ERROR",
            )

        idx = raw_page - 1
        # Use a fresh reader when duplicating an already-added page so independent
        # rotations on duplicated copies never mutate each other.
        if idx in used_indices:
            dup_reader = PdfReader(BytesIO(pdf_bytes))
            page_obj = dup_reader.pages[idx]
        else:
            used_indices.add(idx)
            page_obj = base_reader.pages[idx]
        if raw_rotate:
            page_obj.rotate(raw_rotate)
        writer.add_page(page_obj)

    out = BytesIO()
    writer.write(out)
    return out.getvalue()
