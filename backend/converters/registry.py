"""Dispatch registry mapping (source, target) pairs to handlers and metadata."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from io import BytesIO
from typing import Any

from PIL import Image
from pypdf import PdfWriter

from config import settings
from converters.image import (
    convert_image_bytes,
    load_oriented_image,
    pack_images_iter,
)
from converters.office import (
    check_deadline,
    MIME_DOCX,
    MIME_PPTX,
    convert_with_libreoffice,
    images_to_docx_iter,
    images_to_pptx_iter,
    text_to_docx,
    text_to_pptx,
)
from converters.options import (
    MERGE_WARNINGS,
    conversion_mode,
    effective_render_scale,
    get_image_max_dim_payload,
    get_image_quality_payload,
    get_modes_payload,
    get_ocr_languages_payload,
    image_max_dim,
    image_quality,
    ocr_language,
)
from converters.pdf import MIME_PDF, append_pdf_pages, iter_pdf_pages, pdf_to_docx
from converters.text import MIME_TXT, extract_text, text_to_pdf
from validators import ValidationError

ConverterHandler = Callable[[bytes, str, str], tuple[bytes, str, str]]


@dataclass(frozen=True)
class ConverterSpec:
    """Converter dispatch entry bundling a handler with engine and fidelity metadata."""

    handler: ConverterHandler
    engine: str
    lossy: bool = False
    warning: str | None = None
    modes: tuple[str, ...] = ("standard",)

    def run(
        self, file_bytes: bytes, base_name: str, target: str
    ) -> tuple[bytes, str, str]:
        """Execute the registered conversion handler."""
        return self.handler(file_bytes, base_name, target)


def _img_to_docx(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    data = images_to_docx_iter([load_oriented_image(file_bytes)], owns_images=True)
    return data, f"{base_name}.docx", MIME_DOCX


def _img_to_pptx(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    data = images_to_pptx_iter([load_oriented_image(file_bytes)], owns_images=True)
    return data, f"{base_name}.pptx", MIME_PPTX


def _to_pdf_bytes(file_bytes: bytes, source: str) -> bytes:
    """Normalize any supported format into PDF bytes for rendering or merging."""
    if source == "pdf":
        return file_bytes
    if source in ("png", "jpeg"):
        data, _, _ = convert_image_bytes(file_bytes, "tmp", "pdf")
        return data
    if source in ("docx", "pptx"):
        return convert_with_libreoffice(file_bytes, source, "pdf").getvalue()
    if source == "txt":
        return text_to_pdf(file_bytes.decode("utf-8", errors="replace")).getvalue()
    raise ValidationError(f"Cannot normalize {source} to PDF.")


def _doc_to_images(source: str) -> ConverterHandler:
    def handler(
        file_bytes: bytes, base_name: str, target: str
    ) -> tuple[bytes, str, str]:
        pdf_bytes = _to_pdf_bytes(file_bytes, source)
        pages = iter_pdf_pages(
            pdf_bytes, scale=effective_render_scale(settings.pdf_render_scale)
        )
        return pack_images_iter(pages, base_name, target, owns_images=True)

    return handler


def _text_based(source: str, target: str) -> ConverterHandler:
    def handler(
        file_bytes: bytes, base_name: str, _target: str
    ) -> tuple[bytes, str, str]:
        text = extract_text(file_bytes, source)
        if target == "txt":
            return text.encode("utf-8"), f"{base_name}.txt", MIME_TXT
        if target == "pdf":
            return text_to_pdf(text).getvalue(), f"{base_name}.pdf", MIME_PDF
        if target == "docx":
            return text_to_docx(text), f"{base_name}.docx", MIME_DOCX
        if target == "pptx":
            return text_to_pptx(text), f"{base_name}.pptx", MIME_PPTX
        raise ValidationError(f"Unsupported target: {target}")

    return handler


def _passthrough(ext: str, mime: str) -> ConverterHandler:
    def handler(
        file_bytes: bytes, base_name: str, _target: str
    ) -> tuple[bytes, str, str]:
        return file_bytes, f"{base_name}.{ext}", mime

    return handler


def _office_to_pdf(source: str) -> ConverterHandler:
    def handler(
        file_bytes: bytes, base_name: str, _target: str
    ) -> tuple[bytes, str, str]:
        data = convert_with_libreoffice(file_bytes, source, "pdf").getvalue()
        return data, f"{base_name}.pdf", MIME_PDF

    return handler


def _pdf_to_docx_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return pdf_to_docx(file_bytes), f"{base_name}.docx", MIME_DOCX


def _pdf_to_pptx_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    pages = iter_pdf_pages(
        file_bytes, scale=effective_render_scale(settings.pdf_render_scale)
    )
    return images_to_pptx_iter(pages, owns_images=True), f"{base_name}.pptx", MIME_PPTX


_OCR_WARNING = (
    "OCR text extraction (English) depends on image clarity; "
    "layout and graphics are dropped."
)
_DOC_IMAGE_WARNING = (
    "Pages are rasterized to images (multi-page documents return a ZIP)."
)
_TXT_IMAGE_WARNING = "Text is rendered to pages and rasterized to images."
_TEXT_ONLY_WARNING = (
    "Text-only extraction; layout and embedded images are not preserved."
)

DISPATCH_TABLE: dict[tuple[str, str], ConverterSpec] = {
    # Image -> Any
    ("png", "png"): ConverterSpec(convert_image_bytes, engine="pillow", lossy=False),
    ("png", "jpeg"): ConverterSpec(
        convert_image_bytes,
        engine="pillow",
        lossy=True,
        warning="JPEG compression is lossy and drops transparency.",
        modes=("standard", "fast", "high_quality"),
    ),
    ("png", "pdf"): ConverterSpec(convert_image_bytes, engine="pillow", lossy=False),
    ("png", "docx"): ConverterSpec(
        _img_to_docx, engine="pillow+python-docx", lossy=False
    ),
    ("png", "pptx"): ConverterSpec(
        _img_to_pptx, engine="pillow+python-pptx", lossy=False
    ),
    ("png", "txt"): ConverterSpec(
        _text_based("png", "txt"),
        engine="pytesseract",
        lossy=True,
        warning=_OCR_WARNING,
    ),
    ("jpeg", "png"): ConverterSpec(convert_image_bytes, engine="pillow", lossy=False),
    ("jpeg", "jpeg"): ConverterSpec(
        convert_image_bytes,
        engine="pillow",
        lossy=False,
        modes=("standard", "fast", "high_quality"),
    ),
    ("jpeg", "pdf"): ConverterSpec(convert_image_bytes, engine="pillow", lossy=False),
    ("jpeg", "docx"): ConverterSpec(
        _img_to_docx, engine="pillow+python-docx", lossy=False
    ),
    ("jpeg", "pptx"): ConverterSpec(
        _img_to_pptx, engine="pillow+python-pptx", lossy=False
    ),
    ("jpeg", "txt"): ConverterSpec(
        _text_based("jpeg", "txt"),
        engine="pytesseract",
        lossy=True,
        warning=_OCR_WARNING,
    ),
    # Office -> PDF (LibreOffice headless)
    ("docx", "pdf"): ConverterSpec(
        _office_to_pdf("docx"), engine="libreoffice", lossy=False
    ),
    ("pptx", "pdf"): ConverterSpec(
        _office_to_pdf("pptx"), engine="libreoffice", lossy=False
    ),
    # PDF -> DOCX / PPTX
    ("pdf", "docx"): ConverterSpec(
        _pdf_to_docx_handler,
        engine="pdf2docx",
        lossy=True,
        warning=(
            "Complex layouts may differ; auto mode falls back to page images if "
            "structured conversion fails. Choose Editable or OCR for editable text."
        ),
        modes=(
            "standard",
            "auto",
            "editable",
            "layout",
            "ocr",
            "fast",
            "high_quality",
        ),
    ),
    ("pdf", "pptx"): ConverterSpec(
        _pdf_to_pptx_handler,
        engine="pypdfium2+python-pptx",
        lossy=True,
        warning="PDF->PPTX renders each page as an image slide (not editable text).",
        modes=("standard", "fast", "high_quality"),
    ),
    # Document -> Images
    ("pdf", "png"): ConverterSpec(
        _doc_to_images("pdf"),
        engine="pypdfium2+pillow",
        lossy=True,
        warning=_DOC_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("pdf", "jpeg"): ConverterSpec(
        _doc_to_images("pdf"),
        engine="pypdfium2+pillow",
        lossy=True,
        warning=_DOC_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("docx", "png"): ConverterSpec(
        _doc_to_images("docx"),
        engine="libreoffice+pypdfium2",
        lossy=True,
        warning=_DOC_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("docx", "jpeg"): ConverterSpec(
        _doc_to_images("docx"),
        engine="libreoffice+pypdfium2",
        lossy=True,
        warning=_DOC_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("pptx", "png"): ConverterSpec(
        _doc_to_images("pptx"),
        engine="libreoffice+pypdfium2",
        lossy=True,
        warning=_DOC_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("pptx", "jpeg"): ConverterSpec(
        _doc_to_images("pptx"),
        engine="libreoffice+pypdfium2",
        lossy=True,
        warning=_DOC_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("txt", "png"): ConverterSpec(
        _doc_to_images("txt"),
        engine="reportlab+pypdfium2",
        lossy=True,
        warning=_TXT_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    ("txt", "jpeg"): ConverterSpec(
        _doc_to_images("txt"),
        engine="reportlab+pypdfium2",
        lossy=True,
        warning=_TXT_IMAGE_WARNING,
        modes=("standard", "fast", "high_quality"),
    ),
    # Remaining Document -> Document
    ("txt", "txt"): ConverterSpec(
        _text_based("txt", "txt"), engine="passthrough", lossy=False
    ),
    ("txt", "pdf"): ConverterSpec(
        _text_based("txt", "pdf"), engine="reportlab", lossy=False
    ),
    ("txt", "docx"): ConverterSpec(
        _text_based("txt", "docx"), engine="python-docx", lossy=False
    ),
    ("txt", "pptx"): ConverterSpec(
        _text_based("txt", "pptx"), engine="python-pptx", lossy=False
    ),
    ("pdf", "txt"): ConverterSpec(
        _text_based("pdf", "txt"),
        engine="pypdf+pytesseract",
        lossy=True,
        warning=(
            "Text-only extraction drops images and formatting; "
            "scanned PDFs fall back to English OCR."
        ),
        modes=("standard", "ocr"),
    ),
    ("pdf", "pdf"): ConverterSpec(
        _passthrough("pdf", MIME_PDF), engine="passthrough", lossy=False
    ),
    ("docx", "txt"): ConverterSpec(
        _text_based("docx", "txt"),
        engine="python-docx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    ),
    ("docx", "docx"): ConverterSpec(
        _passthrough("docx", MIME_DOCX), engine="passthrough", lossy=False
    ),
    ("docx", "pptx"): ConverterSpec(
        _text_based("docx", "pptx"),
        engine="python-docx+python-pptx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    ),
    ("pptx", "txt"): ConverterSpec(
        _text_based("pptx", "txt"),
        engine="python-pptx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    ),
    ("pptx", "docx"): ConverterSpec(
        _text_based("pptx", "docx"),
        engine="python-pptx+python-docx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    ),
    ("pptx", "pptx"): ConverterSpec(
        _passthrough("pptx", MIME_PPTX), engine="passthrough", lossy=False
    ),
}

CONVERTER_REGISTRY = DISPATCH_TABLE


def convert_file(
    file_bytes: bytes,
    source: str,
    target: str,
    base_name: str,
    *,
    mode: str = "standard",
    quality: int | None = None,
    ocr_lang: str = "eng",
    max_dim: int | None = None,
) -> tuple[bytes, str, str]:
    """Convert a single validated file using the registered dispatch table."""
    spec = DISPATCH_TABLE.get((source, target))
    if spec is None:
        raise ValidationError(f"Conversion from {source} to {target} is not supported.")
    with (
        conversion_mode(mode),
        image_quality(quality),
        ocr_language(ocr_lang),
        image_max_dim(max_dim),
    ):
        return spec.run(file_bytes, base_name, target)


def merge_files(
    items: list[tuple[bytes, str, str]],
    target: str,
    *,
    mode: str = "standard",
    quality: int | None = None,
    ocr_lang: str = "eng",
    max_dim: int | None = None,
) -> tuple[bytes, str, str]:
    """Merge multiple validated files (even across formats) into one output."""
    with (
        conversion_mode(mode),
        image_quality(quality),
        ocr_language(ocr_lang),
        image_max_dim(max_dim),
    ):
        return _merge_files_impl(items, target)


def _merge_files_impl(
    items: list[tuple[bytes, str, str]], target: str
) -> tuple[bytes, str, str]:
    if target == "pdf":
        writer = PdfWriter()
        total_pages = 0
        for file_bytes, source, _ in items:
            check_deadline("Merge exceeded time budget. Try fewer or smaller files.")
            pdf_bytes = _to_pdf_bytes(file_bytes, source)
            total_pages = append_pdf_pages(writer, pdf_bytes, total_pages)
        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue(), "merged.pdf", MIME_PDF

    if target in ("txt", "docx", "pptx"):
        sections = []
        for file_bytes, source, name in items:
            check_deadline("Merge exceeded time budget. Try fewer or smaller files.")
            extracted = extract_text(file_bytes, source).strip()
            sections.append(f"--- {name} ---\n{extracted}")
        combined = "\n\n".join(sections)
        if target == "txt":
            return combined.encode("utf-8"), "merged.txt", MIME_TXT
        if target == "docx":
            return text_to_docx(combined), "merged.docx", MIME_DOCX
        return text_to_pptx(combined), "merged.pptx", MIME_PPTX

    if target in ("png", "jpeg"):
        render_scale = effective_render_scale(settings.pdf_render_scale)

        def _merged_image_stream() -> Iterator[Image.Image]:
            yielded = 0
            for file_bytes, source, _ in items:
                check_deadline(
                    "Merge exceeded time budget. Try fewer or smaller files."
                )
                if source in ("png", "jpeg"):
                    yielded += 1
                    if yielded > settings.max_pdf_pages:
                        raise ValidationError(
                            f"Merged image count exceeds the {settings.max_pdf_pages}-page limit.",
                            code="TOO_MANY_PAGES",
                        )
                    yield load_oriented_image(file_bytes)
                else:
                    pdf_bytes = _to_pdf_bytes(file_bytes, source)
                    for page_img in iter_pdf_pages(pdf_bytes, scale=render_scale):
                        yielded += 1
                        if yielded > settings.max_pdf_pages:
                            page_img.close()
                            raise ValidationError(
                                f"Merged image count exceeds the {settings.max_pdf_pages}-page limit.",
                                code="TOO_MANY_PAGES",
                            )
                        yield page_img

        return pack_images_iter(
            _merged_image_stream(), "merged", target, owns_images=True
        )

    raise ValidationError(f"Unsupported merge target format: {target}")


def get_formats_payload() -> dict[str, Any]:
    """Build the public /formats payload describing routes, metadata, and limits."""
    return {
        "formats": list(settings.supported_formats),
        "matrix": [
            {
                "source": source,
                "target": target,
                "engine": spec.engine,
                "lossy": spec.lossy,
                "warning": spec.warning,
                "modes": list(spec.modes),
            }
            for (source, target), spec in sorted(DISPATCH_TABLE.items())
        ],
        "modes": get_modes_payload(),
        "image_quality": get_image_quality_payload(),
        "image_max_dim": get_image_max_dim_payload(),
        "ocr_languages": get_ocr_languages_payload(),
        "merge_warnings": dict(MERGE_WARNINGS),
        "limits": settings.public_limits(),
        "features": {
            **settings.feature_flags(),
            "page_range": True,
            "jpeg_quality": True,
            "ocr_lang": True,
            "output_name": True,
            "strip_metadata": True,
            "image_resize": True,
            "pdf_rotate": True,
            "conversion_warnings": True,
        },
    }
