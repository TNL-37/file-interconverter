"""Enhanced OCR helpers: preprocessing, OSD auto-orientation, and searchable PDFs."""

from __future__ import annotations

from io import BytesIO
import re
import threading
from typing import Any

from PIL import Image, ImageFilter, ImageOps
from pypdf import PdfReader, PdfWriter
import pytesseract

from converters.office import check_deadline
from converters.options import add_conversion_warning

_LANG_LOCK = threading.Lock()
_LANG_CACHE: tuple[str, ...] | None = None
_ROTATE_RE = re.compile(r"Rotate:\s*(\d+)")


def reset_ocr_lang_cache() -> None:
    """Clear cached Tesseract language packs (intended for tests)."""
    global _LANG_CACHE
    with _LANG_LOCK:
        _LANG_CACHE = None


def get_installed_ocr_languages(*, use_cache: bool = True) -> tuple[str, ...]:
    """Return Tesseract language packs genuinely installed on the host."""
    global _LANG_CACHE
    with _LANG_LOCK:
        if use_cache and _LANG_CACHE is not None:
            return _LANG_CACHE
    try:
        langs = tuple(
            sorted(
                str(lang).strip().lower()
                for lang in pytesseract.get_languages(config="")
                if str(lang).strip()
            )
        )
    except Exception:
        langs = ()
    with _LANG_LOCK:
        _LANG_CACHE = langs
    return langs


def check_ocr_language_availability(lang: str) -> None:
    """Emit a structured warning when requested OCR language packs are missing."""
    installed = get_installed_ocr_languages()
    if not installed:
        return
    requested = [part.strip().lower() for part in lang.split("+") if part.strip()]
    missing = [part for part in requested if part not in installed]
    if missing:
        add_conversion_warning(
            "OCR_LANG_MISSING",
            f"Requested OCR language pack(s) not installed: {', '.join(missing)}. "
            "Recognition accuracy may degrade or fail.",
            editable=True,
            fallback_used=False,
        )


def preprocess_image_for_ocr(img: Image.Image) -> Image.Image:
    """Apply bounded Pillow-only grayscale, autocontrast, and sharpen for OCR."""
    gray = ImageOps.grayscale(img)
    try:
        contrasted = ImageOps.autocontrast(gray, cutoff=1)
        try:
            sharpened = contrasted.filter(ImageFilter.SHARPEN)
            return sharpened
        finally:
            if contrasted is not gray:
                contrasted.close()
    finally:
        gray.close()


def auto_orient_image_with_osd(img: Image.Image) -> tuple[Image.Image, int]:
    """Detect clockwise page orientation via Tesseract OSD and rotate upright."""
    try:
        osd = pytesseract.image_to_osd(img)
        match = _ROTATE_RE.search(str(osd))
        if not match:
            return img, 0
        angle = int(match.group(1)) % 360
        if angle in (90, 180, 270):
            return img.rotate(-angle, expand=True), angle
    except Exception:
        return img, 0
    return img, 0


def run_image_ocr(
    img: Image.Image,
    *,
    lang: str = "eng",
    preprocess: bool = False,
    auto_orient: bool = False,
) -> tuple[str, int]:
    """Run OCR text extraction on one image with optional preprocess/auto-orient."""
    working = img
    created_objs: list[Any] = []
    rotated_deg = 0
    try:
        if auto_orient:
            oriented, rotated_deg = auto_orient_image_with_osd(working)
            if oriented is not working:
                created_objs.append(oriented)
                working = oriented
        if preprocess:
            pre = preprocess_image_for_ocr(working)
            created_objs.append(pre)
            working = pre
        check_ocr_language_availability(lang)
        text = str(pytesseract.image_to_string(working, lang=lang))
        return text, rotated_deg
    finally:
        for obj in reversed(created_objs):
            close_fn = getattr(obj, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass


def images_to_searchable_pdf(
    images: list[Image.Image],
    *,
    lang: str = "eng",
    preprocess: bool = False,
    auto_orient: bool = False,
    owns_images: bool = False,
) -> tuple[bytes, int]:
    """Convert images into a searchable multi-page PDF via Tesseract."""
    check_ocr_language_availability(lang)
    writer = PdfWriter()
    rotated_count = 0
    try:
        for img in images:
            check_deadline("OCR searchable PDF generation timed out.")
            working = img
            created_objs: list[Any] = []
            try:
                if auto_orient:
                    oriented, deg = auto_orient_image_with_osd(working)
                    if deg:
                        rotated_count += 1
                    if oriented is not working:
                        created_objs.append(oriented)
                        working = oriented
                if preprocess:
                    pre = preprocess_image_for_ocr(working)
                    created_objs.append(pre)
                    working = pre
                raw_pdf = pytesseract.image_to_pdf_or_hocr(
                    working, lang=lang, extension="pdf"
                )
                reader = PdfReader(BytesIO(raw_pdf))
                for page in reader.pages:
                    writer.add_page(page)
            finally:
                for obj in reversed(created_objs):
                    close_fn = getattr(obj, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
                if owns_images:
                    close_fn = getattr(img, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass
        out = BytesIO()
        writer.write(out)
        add_conversion_warning(
            "OCR_SEARCHABLE_PDF_NOTICE",
            "Searchable PDF created with Tesseract OCR; recognition accuracy depends "
            "on scan quality and installed language packs.",
            editable=True,
            fallback_used=False,
        )
        return out.getvalue(), rotated_count
    finally:
        if owns_images:
            for img in images:
                close_fn = getattr(img, "close", None)
                if callable(close_fn):
                    try:
                        close_fn()
                    except Exception:
                        pass
