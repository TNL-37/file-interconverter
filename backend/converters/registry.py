"""Dispatch registry mapping (source, target) pairs to handlers and metadata."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import json
import threading
from io import BytesIO
from typing import Any

from PIL import Image
from pypdf import PdfWriter

from config import settings
from converters.image import (
    MIME_ICO,
    RASTER_IMAGE_FORMATS,
    convert_image_bytes,
    convert_to_ico_bytes,
    get_available_image_formats,
    load_oriented_image,
    pack_images_iter,
)
from converters.markup import (
    MIME_HTML,
    MIME_MD,
    docx_to_html,
    docx_to_markdown,
    html_to_markdown,
    html_to_pdf,
    html_to_txt,
    pdf_to_markdown,
    pptx_to_markdown,
    txt_to_html,
    markdown_to_docx,
    markdown_to_html,
    markdown_to_pdf,
    txt_to_markdown,
)
from converters.ocr import images_to_searchable_pdf
from converters.office import (
    MIME_DOCX,
    MIME_PPTX,
    check_deadline,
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
    get_conversion_mode,
    get_csv_delimiter,
    get_formula_mode,
    get_image_max_dim_payload,
    get_image_quality_payload,
    get_modes_payload,
    get_ocr_auto_orient,
    get_ocr_lang,
    get_ocr_languages_payload,
    get_ocr_preprocess,
    get_sheet_name,
    image_max_dim,
    image_quality,
    ocr_auto_orient,
    ocr_language,
    ocr_preprocessing,
    spreadsheet_options,
)
from converters.pdf import MIME_PDF, append_pdf_pages, iter_pdf_pages, pdf_to_docx
from converters.spreadsheet import (
    MIME_CSV,
    MIME_JSON,
    MIME_XLSX,
    csv_to_json,
    csv_to_pdf,
    csv_to_xlsx,
    json_to_csv,
    json_to_pdf,
    json_to_txt,
    json_to_xlsx,
    xlsx_to_csv,
    xlsx_to_json,
    xlsx_to_pdf,
)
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


def _img_to_pdf_handler(
    file_bytes: bytes, base_name: str, target: str
) -> tuple[bytes, str, str]:
    if get_conversion_mode() == "ocr":
        img = load_oriented_image(file_bytes)
        data, _ = images_to_searchable_pdf(
            [img],
            lang=get_ocr_lang(),
            preprocess=get_ocr_preprocess(),
            auto_orient=get_ocr_auto_orient(),
            owns_images=True,
        )
        return data, f"{base_name}.pdf", MIME_PDF
    return convert_image_bytes(file_bytes, base_name, target)


def _pdf_to_pdf_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    if get_conversion_mode() == "ocr":
        scale = effective_render_scale(settings.pdf_render_scale, mode="ocr")
        pages = list(iter_pdf_pages(file_bytes, scale=scale))
        data, _ = images_to_searchable_pdf(
            pages,
            lang=get_ocr_lang(),
            preprocess=get_ocr_preprocess(),
            auto_orient=get_ocr_auto_orient(),
            owns_images=True,
        )
        return data, f"{base_name}.pdf", MIME_PDF
    return file_bytes, f"{base_name}.pdf", MIME_PDF


def _to_pdf_bytes(file_bytes: bytes, source: str) -> bytes:
    """Normalize any supported format into PDF bytes for rendering or merging."""
    if source == "pdf":
        return file_bytes
    if source in RASTER_IMAGE_FORMATS:
        data, _, _ = convert_image_bytes(file_bytes, "tmp", "pdf")
        return data
    if source in ("docx", "pptx"):
        return convert_with_libreoffice(file_bytes, source, "pdf").getvalue()
    if source == "txt":
        return text_to_pdf(file_bytes.decode("utf-8", errors="replace")).getvalue()
    if source == "md":
        return markdown_to_pdf(file_bytes)
    if source == "html":
        return html_to_pdf(file_bytes)
    if source == "csv":
        data, _, _ = csv_to_pdf(file_bytes, "csv", delimiter=get_csv_delimiter())
        return data
    if source == "xlsx":
        data, _, _ = xlsx_to_pdf(
            file_bytes,
            "sheet",
            sheet=get_sheet_name(),
            formula_mode=get_formula_mode(),
        )
        return data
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


def _xlsx_to_csv_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return xlsx_to_csv(
        file_bytes,
        base_name,
        sheet=get_sheet_name(),
        delimiter=get_csv_delimiter(),
        formula_mode=get_formula_mode(),
    )


def _csv_to_xlsx_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return csv_to_xlsx(file_bytes, base_name, delimiter=get_csv_delimiter())


def _xlsx_to_json_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return xlsx_to_json(
        file_bytes,
        base_name,
        sheet=get_sheet_name(),
        formula_mode=get_formula_mode(),
    )


def _json_to_xlsx_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return json_to_xlsx(file_bytes, base_name)


def _xlsx_to_pdf_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return xlsx_to_pdf(
        file_bytes,
        base_name,
        sheet=get_sheet_name(),
        formula_mode=get_formula_mode(),
    )


def _csv_to_pdf_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return csv_to_pdf(file_bytes, base_name, delimiter=get_csv_delimiter())


def _md_to_html_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return markdown_to_html(file_bytes, title=base_name), f"{base_name}.html", MIME_HTML


def _md_to_pdf_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return markdown_to_pdf(file_bytes), f"{base_name}.pdf", MIME_PDF


def _md_to_docx_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return markdown_to_docx(file_bytes), f"{base_name}.docx", MIME_DOCX


def _txt_to_md_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return txt_to_markdown(file_bytes), f"{base_name}.md", MIME_MD


def _docx_to_md_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return docx_to_markdown(file_bytes), f"{base_name}.md", MIME_MD


def _html_to_pdf_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return html_to_pdf(file_bytes), f"{base_name}.pdf", MIME_PDF


def _csv_to_json_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return csv_to_json(file_bytes, base_name, delimiter=get_csv_delimiter())


def _json_to_csv_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return json_to_csv(file_bytes, base_name, delimiter=get_csv_delimiter())


def _json_to_pdf_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return json_to_pdf(file_bytes, base_name)


def _json_to_txt_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return json_to_txt(file_bytes, base_name)


def _txt_to_html_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return txt_to_html(file_bytes, title=base_name), f"{base_name}.html", MIME_HTML


def _html_to_txt_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return html_to_txt(file_bytes), f"{base_name}.txt", MIME_TXT


def _html_to_md_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return html_to_markdown(file_bytes), f"{base_name}.md", MIME_MD


def _docx_to_html_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return docx_to_html(file_bytes, title=base_name), f"{base_name}.html", MIME_HTML


def _pptx_to_md_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return pptx_to_markdown(file_bytes), f"{base_name}.md", MIME_MD


def _pdf_to_md_handler(
    file_bytes: bytes, base_name: str, _target: str
) -> tuple[bytes, str, str]:
    return pdf_to_markdown(file_bytes), f"{base_name}.md", MIME_MD


_OCR_WARNING = (
    "OCR text extraction depends on image clarity and installed language packs; "
    "layout and graphics are dropped."
)
_DOC_IMAGE_WARNING = "Pages are rasterized to images (multi-page documents return a ZIP; TIFF stays multi-page)."
_TXT_IMAGE_WARNING = "Text is rendered to pages and rasterized to images."
_TEXT_ONLY_WARNING = (
    "Text-only extraction; layout and embedded images are not preserved."
)
_HTML_OFFLINE_WARNING = "Offline safe HTML rendering ignores scripts, styles, iframes, and remote resources."
_LOSSY_IMG_TARGETS = frozenset({"jpeg", "webp", "avif", "heic", "heif"})
_ALPHA_DROPPING_TARGETS = frozenset({"jpeg", "bmp"})


def _build_dispatch_table() -> dict[tuple[str, str], ConverterSpec]:
    img_formats = get_available_image_formats()
    table: dict[tuple[str, str], ConverterSpec] = {}

    # Image -> Image, PDF, DOCX, PPTX, TXT
    for src in img_formats:
        src_engine = "pillow-heif+pillow" if src in ("heic", "heif") else "pillow"
        for tgt in img_formats:
            tgt_engine = (
                "pillow-heif+pillow"
                if (src in ("heic", "heif") or tgt in ("heic", "heif"))
                else "pillow"
            )
            lossy = tgt in _LOSSY_IMG_TARGETS and not (src == tgt == "jpeg")
            warning = None
            if tgt == "jpeg" and src != "jpeg":
                warning = "JPEG compression is lossy and drops transparency."
            elif tgt == "bmp" and src != "bmp":
                warning = (
                    "BMP drops transparency and produces large uncompressed output."
                )
            elif tgt in ("webp", "avif", "heic", "heif") and src != tgt:
                warning = (
                    f"{tgt.upper()} uses lossy encoding tuned by the quality slider."
                )
            modes = (
                ("standard", "fast", "high_quality")
                if tgt in _LOSSY_IMG_TARGETS
                else ("standard",)
            )
            table[(src, tgt)] = ConverterSpec(
                convert_image_bytes,
                engine=tgt_engine,
                lossy=lossy,
                warning=warning,
                modes=modes,
            )

        table[(src, "pdf")] = ConverterSpec(
            _img_to_pdf_handler,
            engine=f"{src_engine}+pytesseract",
            lossy=False,
            warning="Use Force OCR mode to embed a searchable text layer.",
            modes=("standard", "ocr"),
        )
        table[(src, "docx")] = ConverterSpec(
            _img_to_docx, engine=f"{src_engine}+python-docx", lossy=False
        )
        table[(src, "pptx")] = ConverterSpec(
            _img_to_pptx, engine=f"{src_engine}+python-pptx", lossy=False
        )
        table[(src, "txt")] = ConverterSpec(
            _text_based(src, "txt"),
            engine="pytesseract",
            lossy=True,
            warning=_OCR_WARNING,
        )

    # Office -> PDF (LibreOffice headless)
    table[("docx", "pdf")] = ConverterSpec(
        _office_to_pdf("docx"), engine="libreoffice", lossy=False
    )
    table[("pptx", "pdf")] = ConverterSpec(
        _office_to_pdf("pptx"), engine="libreoffice", lossy=False
    )

    # PDF -> DOCX / PPTX
    table[("pdf", "docx")] = ConverterSpec(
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
    )
    table[("pdf", "pptx")] = ConverterSpec(
        _pdf_to_pptx_handler,
        engine="pypdfium2+python-pptx",
        lossy=True,
        warning="PDF->PPTX renders each page as an image slide (not editable text).",
        modes=("standard", "fast", "high_quality"),
    )

    # Document -> Images
    for doc_src, eng, warn in (
        ("pdf", "pypdfium2+pillow", _DOC_IMAGE_WARNING),
        ("docx", "libreoffice+pypdfium2", _DOC_IMAGE_WARNING),
        ("pptx", "libreoffice+pypdfium2", _DOC_IMAGE_WARNING),
        ("txt", "reportlab+pypdfium2", _TXT_IMAGE_WARNING),
    ):
        for img_tgt in img_formats:
            table[(doc_src, img_tgt)] = ConverterSpec(
                _doc_to_images(doc_src),
                engine=eng,
                lossy=True,
                warning=warn,
                modes=("standard", "fast", "high_quality"),
            )

    # Remaining Document -> Document
    table[("txt", "txt")] = ConverterSpec(
        _text_based("txt", "txt"), engine="passthrough", lossy=False
    )
    table[("txt", "pdf")] = ConverterSpec(
        _text_based("txt", "pdf"), engine="reportlab", lossy=False
    )
    table[("txt", "docx")] = ConverterSpec(
        _text_based("txt", "docx"), engine="python-docx", lossy=False
    )
    table[("txt", "pptx")] = ConverterSpec(
        _text_based("txt", "pptx"), engine="python-pptx", lossy=False
    )
    table[("txt", "md")] = ConverterSpec(
        _txt_to_md_handler, engine="markdown-escaper", lossy=False
    )

    table[("pdf", "txt")] = ConverterSpec(
        _text_based("pdf", "txt"),
        engine="pypdf+pytesseract",
        lossy=True,
        warning=(
            "Text-only extraction drops images and formatting; "
            "scanned PDFs fall back to OCR."
        ),
        modes=("standard", "ocr"),
    )
    table[("pdf", "pdf")] = ConverterSpec(
        _pdf_to_pdf_handler,
        engine="passthrough+pytesseract",
        lossy=False,
        warning="Use Force OCR mode to convert a scanned PDF into a searchable PDF.",
        modes=("standard", "ocr"),
    )

    table[("docx", "txt")] = ConverterSpec(
        _text_based("docx", "txt"),
        engine="python-docx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    )
    table[("docx", "docx")] = ConverterSpec(
        _passthrough("docx", MIME_DOCX), engine="passthrough", lossy=False
    )
    table[("docx", "pptx")] = ConverterSpec(
        _text_based("docx", "pptx"),
        engine="python-docx+python-pptx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    )
    table[("docx", "md")] = ConverterSpec(
        _docx_to_md_handler,
        engine="python-docx+markdown",
        lossy=True,
        warning="Preserves headings, emphasis, lists, and tables; images are dropped.",
    )

    table[("pptx", "txt")] = ConverterSpec(
        _text_based("pptx", "txt"),
        engine="python-pptx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    )
    table[("pptx", "docx")] = ConverterSpec(
        _text_based("pptx", "docx"),
        engine="python-pptx+python-docx",
        lossy=True,
        warning=_TEXT_ONLY_WARNING,
    )
    table[("pptx", "pptx")] = ConverterSpec(
        _passthrough("pptx", MIME_PPTX), engine="passthrough", lossy=False
    )

    # Markdown & Safe Offline HTML
    table[("md", "md")] = ConverterSpec(
        _passthrough("md", MIME_MD), engine="passthrough", lossy=False
    )
    table[("md", "html")] = ConverterSpec(
        _md_to_html_handler, engine="markdown-it-py", lossy=False
    )
    table[("md", "pdf")] = ConverterSpec(
        _md_to_pdf_handler, engine="markdown-it-py+reportlab", lossy=False
    )
    table[("md", "docx")] = ConverterSpec(
        _md_to_docx_handler, engine="markdown-it-py+python-docx", lossy=False
    )
    table[("md", "txt")] = ConverterSpec(
        _text_based("md", "txt"), engine="passthrough", lossy=False
    )
    table[("html", "html")] = ConverterSpec(
        _passthrough("html", MIME_HTML), engine="passthrough", lossy=False
    )
    table[("html", "pdf")] = ConverterSpec(
        _html_to_pdf_handler,
        engine="html.parser+reportlab",
        lossy=True,
        warning=_HTML_OFFLINE_WARNING,
    )

    # Spreadsheets (XLSX <-> CSV <-> JSON, XLSX/CSV -> PDF)
    table[("xlsx", "xlsx")] = ConverterSpec(
        _passthrough("xlsx", MIME_XLSX), engine="passthrough", lossy=False
    )
    table[("xlsx", "csv")] = ConverterSpec(
        _xlsx_to_csv_handler,
        engine="openpyxl+csv",
        lossy=True,
        warning=(
            "Exports values (or formula text with formula_mode=formulas); "
            "multi-sheet workbooks return a ZIP of CSV files."
        ),
    )
    table[("xlsx", "json")] = ConverterSpec(
        _xlsx_to_json_handler,
        engine="openpyxl+json",
        lossy=True,
        warning="Exports tabular worksheet rows as JSON; formatting is dropped.",
    )
    table[("xlsx", "pdf")] = ConverterSpec(
        _xlsx_to_pdf_handler,
        engine="openpyxl+reportlab",
        lossy=True,
        warning="Large sheets are bounded to 2,000 rows and 20 columns per sheet in PDF.",
    )
    table[("csv", "csv")] = ConverterSpec(
        _passthrough("csv", MIME_CSV), engine="passthrough", lossy=False
    )
    table[("csv", "xlsx")] = ConverterSpec(
        _csv_to_xlsx_handler, engine="csv+openpyxl", lossy=False
    )
    table[("csv", "pdf")] = ConverterSpec(
        _csv_to_pdf_handler,
        engine="csv+reportlab",
        lossy=True,
        warning="Large CSV files are bounded to 2,000 rows and 20 columns in PDF.",
    )
    table[("json", "json")] = ConverterSpec(
        _passthrough("json", MIME_JSON), engine="passthrough", lossy=False
    )
    table[("json", "xlsx")] = ConverterSpec(
        _json_to_xlsx_handler,
        engine="json+openpyxl",
        lossy=False,
        warning="Supports JSON arrays of objects, row arrays, or {sheetName: [...]} objects.",
    )

    # Extended markup, document, tabular & favicon (ICO) routes
    table[("txt", "html")] = ConverterSpec(
        _txt_to_html_handler, engine="html-escaper", lossy=False
    )
    table[("html", "txt")] = ConverterSpec(
        _html_to_txt_handler,
        engine="html.parser",
        lossy=True,
        warning=_HTML_OFFLINE_WARNING,
    )
    table[("html", "md")] = ConverterSpec(
        _html_to_md_handler,
        engine="html.parser+markdown",
        lossy=True,
        warning=_HTML_OFFLINE_WARNING,
    )
    table[("docx", "html")] = ConverterSpec(
        _docx_to_html_handler,
        engine="python-docx+markdown-it-py",
        lossy=True,
        warning="Preserves headings, emphasis, lists, and tables; images are dropped.",
    )
    table[("pptx", "md")] = ConverterSpec(
        _pptx_to_md_handler,
        engine="python-pptx+markdown",
        lossy=True,
        warning="Exports slide titles, bullets, and tables; visual styling is dropped.",
    )
    table[("pdf", "md")] = ConverterSpec(
        _pdf_to_md_handler,
        engine="pypdf+pytesseract+markdown",
        lossy=True,
        warning="Text-only Markdown export; layout and images are dropped.",
        modes=("standard", "ocr"),
    )
    table[("csv", "json")] = ConverterSpec(
        _csv_to_json_handler, engine="csv+json", lossy=False
    )
    table[("json", "csv")] = ConverterSpec(
        _json_to_csv_handler,
        engine="json+csv",
        lossy=True,
        warning="Supports tabular JSON arrays or {sheetName: [...]} objects (ZIP if multiple tables).",
    )
    table[("json", "pdf")] = ConverterSpec(
        _json_to_pdf_handler,
        engine="json+reportlab",
        lossy=True,
        warning="Large JSON tables are bounded to 2,000 rows and 20 columns in PDF.",
    )
    table[("json", "txt")] = ConverterSpec(
        _json_to_txt_handler, engine="json", lossy=False
    )
    table[("ico", "ico")] = ConverterSpec(
        _passthrough("ico", MIME_ICO), engine="passthrough", lossy=False
    )
    for img_fmt in img_formats:
        ico_eng = "pillow-heif+pillow" if img_fmt in ("heic", "heif") else "pillow"
        table[(img_fmt, "ico")] = ConverterSpec(
            convert_to_ico_bytes,
            engine=ico_eng,
            lossy=True,
            warning="Packages image as a square multi-size favicon (16–256 px) preserving alpha.",
        )
        table[("ico", img_fmt)] = ConverterSpec(
            convert_image_bytes,
            engine=ico_eng,
            lossy=img_fmt in _LOSSY_IMG_TARGETS,
            warning="Extracts the highest-resolution frame stored inside the ICO file.",
            modes=(
                ("standard", "fast", "high_quality")
                if img_fmt in _LOSSY_IMG_TARGETS
                else ("standard",)
            ),
        )

    return table


DISPATCH_TABLE: dict[tuple[str, str], ConverterSpec] = _build_dispatch_table()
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
    ocr_preprocess: bool = False,
    ocr_auto_orient_flag: bool = False,
    sheet: str | None = None,
    delimiter: str | None = None,
    formula_mode: str = "values",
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
        ocr_preprocessing(ocr_preprocess),
        ocr_auto_orient(ocr_auto_orient_flag),
        spreadsheet_options(
            sheet=sheet, delimiter=delimiter, formula_mode=formula_mode
        ),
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
    ocr_preprocess: bool = False,
    ocr_auto_orient_flag: bool = False,
    sheet: str | None = None,
    delimiter: str | None = None,
    formula_mode: str = "values",
) -> tuple[bytes, str, str]:
    """Merge multiple validated files (even across formats) into one output."""
    with (
        conversion_mode(mode),
        image_quality(quality),
        ocr_language(ocr_lang),
        image_max_dim(max_dim),
        ocr_preprocessing(ocr_preprocess),
        ocr_auto_orient(ocr_auto_orient_flag),
        spreadsheet_options(
            sheet=sheet, delimiter=delimiter, formula_mode=formula_mode
        ),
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

    if target in get_available_image_formats():
        render_scale = effective_render_scale(settings.pdf_render_scale)

        def _merged_image_stream() -> Iterator[Image.Image]:
            yielded = 0
            for file_bytes, source, _ in items:
                check_deadline(
                    "Merge exceeded time budget. Try fewer or smaller files."
                )
                if source in RASTER_IMAGE_FORMATS:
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


_FORMATS_CACHE_LOCK = threading.Lock()
_FORMATS_CACHE_KEY: tuple[Any, ...] | None = None
_FORMATS_CACHE_BYTES: bytes | None = None
_FORMATS_CACHE_STATS: dict[str, int] = {"hits": 0, "misses": 0}


def reset_formats_cache() -> None:
    """Clear the cached /formats JSON payload (used by tests and dynamic config changes)."""
    global _FORMATS_CACHE_KEY, _FORMATS_CACHE_BYTES
    with _FORMATS_CACHE_LOCK:
        _FORMATS_CACHE_KEY = None
        _FORMATS_CACHE_BYTES = None
        _FORMATS_CACHE_STATS["hits"] = 0
        _FORMATS_CACHE_STATS["misses"] = 0


def get_formats_cache_stats() -> dict[str, int]:
    """Return copy of /formats cache hit/miss counters."""
    with _FORMATS_CACHE_LOCK:
        return dict(_FORMATS_CACHE_STATS)


def _formats_cache_key() -> tuple[Any, ...]:
    from converters.ocr import get_installed_ocr_languages

    return (
        tuple(settings.supported_formats),
        settings.queue_mode,
        tuple(sorted(settings.feature_flags().items())),
        tuple(sorted(settings.public_limits().items())),
        get_installed_ocr_languages(),
        tuple(get_available_image_formats()),
        len(DISPATCH_TABLE),
        id(DISPATCH_TABLE),
    )


def get_formats_payload() -> dict[str, Any]:
    """Build the public /formats payload describing routes, metadata, and limits."""
    from converters.ocr import get_installed_ocr_languages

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
        "ocr_installed_languages": list(get_installed_ocr_languages()),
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
            "pdf_compress": True,
            "pdf_split": True,
            "pdf_organize": True,
            "pdf_thumbnails": True,
            "spreadsheets": True,
            "markdown_html": True,
            "modern_images": list(get_available_image_formats()),
            "searchable_pdf_ocr": True,
            "ocr_preprocess": True,
            "image_edit": True,
            "ico_export": True,
            "queue_mode": settings.queue_mode,
        },
    }


def get_formats_payload_json() -> bytes:
    """Return cached UTF-8 JSON bytes for /formats, auto-invalidating on config changes."""
    global _FORMATS_CACHE_KEY, _FORMATS_CACHE_BYTES
    key = _formats_cache_key()
    with _FORMATS_CACHE_LOCK:
        if _FORMATS_CACHE_BYTES is not None and _FORMATS_CACHE_KEY == key:
            _FORMATS_CACHE_STATS["hits"] += 1
            return _FORMATS_CACHE_BYTES
    encoded = json.dumps(
        get_formats_payload(), separators=(",", ":"), ensure_ascii=True
    ).encode("utf-8")
    with _FORMATS_CACHE_LOCK:
        _FORMATS_CACHE_KEY = key
        _FORMATS_CACHE_BYTES = encoded
        _FORMATS_CACHE_STATS["misses"] += 1
    return encoded
