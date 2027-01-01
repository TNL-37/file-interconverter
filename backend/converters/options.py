"""Shared conversion mode definitions, context propagation, and notice catalogs."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO
import re
from typing import Any

from pypdf import PdfReader, PdfWriter

from validators import ValidationError

MIN_IMAGE_QUALITY = 10
MIN_IMAGE_MAX_DIM = 100
MAX_IMAGE_MAX_DIM = 4096
MAX_IMAGE_QUALITY = 100
DEFAULT_IMAGE_QUALITY = 85
MODE_JPEG_QUALITY: dict[str, int] = {
    "fast": 65,
    "standard": 85,
    "ocr": 85,
    "high_quality": 95,
}
MAX_PAGE_RANGE_LENGTH = 128
DEFAULT_OCR_LANG = "eng"
ALLOWED_OCR_LANGS: tuple[dict[str, str], ...] = (
    {"id": "eng", "label": "English"},
    {"id": "hin", "label": "Hindi"},
    {"id": "spa", "label": "Spanish"},
    {"id": "fra", "label": "French"},
    {"id": "deu", "label": "German"},
    {"id": "eng+hin", "label": "English + Hindi"},
)
_ALLOWED_OCR_LANG_IDS: frozenset[str] = frozenset(
    item["id"] for item in ALLOWED_OCR_LANGS
)
MAX_PAGE_RANGE_TOKENS = 50
_PAGE_RANGE_TOKEN_RE = re.compile(r"^(\d+)(?:\s*-\s*(\d+))?$")

SUPPORTED_MODES: tuple[str, ...] = (
    "standard",
    "ocr",
    "high_quality",
    "fast",
    "auto",
    "editable",
    "layout",
)

MODE_CATALOG: tuple[dict[str, str], ...] = (
    {
        "id": "standard",
        "label": "Standard",
        "description": "Balanced default conversion settings.",
    },
    {
        "id": "ocr",
        "label": "Force OCR",
        "description": "Runs Tesseract OCR on PDFs even if embedded text exists.",
    },
    {
        "id": "high_quality",
        "label": "High Quality",
        "description": "Higher DPI rendering (up to 3.5x) for raster and slide outputs.",
    },
    {
        "id": "fast",
        "label": "Fast",
        "description": "Lower DPI rendering (down to 0.75x) for quicker previews.",
    },
    {
        "id": "auto",
        "label": "Auto",
        "description": "Uses structured PDF-to-DOCX conversion with transparent image fallback if needed.",
    },
    {
        "id": "editable",
        "label": "Editable Document",
        "description": "Prioritizes editable text in DOCX (falls back to text/OCR extraction, never image-only pages).",
    },
    {
        "id": "layout",
        "label": "Preserve Layout",
        "description": "Embeds each PDF page as a visual image inside DOCX (non-editable layout preservation).",
    },
)

MERGE_WARNINGS: dict[str, str] = {
    "txt": (
        "Cross-format merge into TXT combines extracted text. "
        "Choose PDF to preserve visual layouts."
    ),
    "docx": (
        "Cross-format merge into DOCX combines extracted text. "
        "Choose PDF to preserve visual layouts."
    ),
    "pptx": (
        "Cross-format merge into PPTX combines extracted text. "
        "Choose PDF to preserve visual layouts."
    ),
}

_active_mode: ContextVar[str] = ContextVar("active_conversion_mode", default="standard")
_active_quality: ContextVar[int | None] = ContextVar(
    "active_image_quality", default=None
)
_active_ocr_lang: ContextVar[str] = ContextVar(
    "active_ocr_lang", default=DEFAULT_OCR_LANG
)
_active_max_dim: ContextVar[int | None] = ContextVar(
    "active_image_max_dim", default=None
)
_active_warnings: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "active_conversion_warnings", default=None
)


def validate_conversion_mode(raw: str | None) -> str:
    """Normalize and validate an optional conversion mode parameter."""
    if raw is None or not raw.strip():
        return "standard"
    normalized = raw.strip().lower()
    if normalized not in SUPPORTED_MODES:
        allowed = ", ".join(SUPPORTED_MODES)
        raise ValidationError(
            f"Unsupported conversion mode. Allowed values: {allowed}.",
            code="VALIDATION_ERROR",
        )
    return normalized


@contextmanager
def conversion_mode(mode: str | None) -> Iterator[str]:
    """Bind a validated conversion mode to the active execution context."""
    validated = validate_conversion_mode(mode)
    token = _active_mode.set(validated)
    try:
        yield validated
    finally:
        _active_mode.reset(token)


def get_conversion_mode() -> str:
    """Return the active conversion mode for the current request context."""
    return _active_mode.get()


def effective_render_scale(base_scale: float, mode: str | None = None) -> float:
    """Adjust PDF rasterization scale according to the active conversion mode."""
    active = mode if mode is not None else get_conversion_mode()
    if active == "fast":
        return max(0.75, round(base_scale * 0.625, 2))
    if active == "high_quality":
        return min(3.5, round(base_scale * 1.5, 2))
    return base_scale


def get_modes_payload() -> list[dict[str, Any]]:
    """Return serializable mode descriptors for GET /formats."""
    return [dict(item) for item in MODE_CATALOG]


def validate_page_range_syntax(raw: str | None) -> str | None:
    """Validate optional 1-based page range syntax (e.g. '1-3, 5')."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if len(cleaned) > MAX_PAGE_RANGE_LENGTH:
        raise ValidationError(
            f"Page range exceeds maximum length ({MAX_PAGE_RANGE_LENGTH} chars).",
            code="VALIDATION_ERROR",
        )
    tokens = [tok.strip() for tok in cleaned.split(",")]
    if len(tokens) > MAX_PAGE_RANGE_TOKENS:
        raise ValidationError(
            f"Page range exceeds maximum segments ({MAX_PAGE_RANGE_TOKENS}).",
            code="VALIDATION_ERROR",
        )
    for token in tokens:
        match = _PAGE_RANGE_TOKEN_RE.match(token)
        if not match:
            raise ValidationError(
                "Invalid page range format. Use e.g. '1-3, 5'.",
                code="VALIDATION_ERROR",
            )
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if start < 1 or end < 1:
            raise ValidationError(
                "Page numbers must be 1 or greater.",
                code="VALIDATION_ERROR",
            )
        if start > end:
            raise ValidationError(
                "Page range start must not exceed end.",
                code="VALIDATION_ERROR",
            )
    return cleaned


def parse_page_range(raw: str | None, total_pages: int) -> list[int] | None:
    """Parse a 1-based page range into deduplicated 0-based page indices."""
    cleaned = validate_page_range_syntax(raw)
    if cleaned is None:
        return None
    indices: list[int] = []
    seen: set[int] = set()
    for token in (tok.strip() for tok in cleaned.split(",")):
        match = _PAGE_RANGE_TOKEN_RE.match(token)
        assert match is not None
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if end > total_pages:
            raise ValidationError(
                f"Page range exceeds PDF page count ({total_pages}).",
                code="VALIDATION_ERROR",
            )
        for page_num in range(start, end + 1):
            idx = page_num - 1
            if idx not in seen:
                seen.add(idx)
                indices.append(idx)
    return indices


def select_pdf_pages(pdf_bytes: bytes, page_range: str | None) -> bytes:
    """Return a PDF containing only the requested 1-based pages (or original bytes)."""
    cleaned = validate_page_range_syntax(page_range)
    if cleaned is None:
        return pdf_bytes
    reader = PdfReader(BytesIO(pdf_bytes))
    indices = parse_page_range(cleaned, len(reader.pages))
    if not indices:
        return pdf_bytes
    writer = PdfWriter()
    for idx in indices:
        writer.add_page(reader.pages[idx])
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def validate_image_quality(raw: str | None) -> int | None:
    """Validate an optional JPEG quality integer between 10 and 100."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if not re.fullmatch(r"\d+", cleaned):
        raise ValidationError(
            f"Image quality must be an integer between {MIN_IMAGE_QUALITY} and {MAX_IMAGE_QUALITY}.",
            code="VALIDATION_ERROR",
        )
    value = int(cleaned)
    if value < MIN_IMAGE_QUALITY or value > MAX_IMAGE_QUALITY:
        raise ValidationError(
            f"Image quality must be an integer between {MIN_IMAGE_QUALITY} and {MAX_IMAGE_QUALITY}.",
            code="VALIDATION_ERROR",
        )
    return value


@contextmanager
def image_quality(quality: int | None) -> Iterator[int | None]:
    """Bind an optional validated image quality override to the request context."""
    validated = validate_image_quality(str(quality)) if quality is not None else None
    token = _active_quality.set(validated)
    try:
        yield validated
    finally:
        _active_quality.reset(token)


def get_image_quality() -> int | None:
    """Return the active explicit JPEG quality override, if any."""
    return _active_quality.get()


def effective_jpeg_quality(
    mode: str | None = None,
    explicit_quality: int | None = None,
) -> int:
    """Resolve JPEG encoder quality from explicit override or active mode."""
    if explicit_quality is not None:
        return explicit_quality
    active_override = get_image_quality()
    if active_override is not None:
        return active_override
    active_mode = mode if mode is not None else get_conversion_mode()
    return MODE_JPEG_QUALITY.get(active_mode, DEFAULT_IMAGE_QUALITY)


def get_image_quality_payload() -> dict[str, int]:
    """Return public JPEG quality bounds and defaults for GET /formats."""
    return {
        "min": MIN_IMAGE_QUALITY,
        "max": MAX_IMAGE_QUALITY,
        "default": DEFAULT_IMAGE_QUALITY,
    }


def validate_ocr_lang(raw: str | None) -> str:
    """Validate an optional Tesseract OCR language code against the allowlist."""
    if raw is None or not raw.strip():
        return DEFAULT_OCR_LANG
    cleaned = raw.strip().lower()
    if cleaned not in _ALLOWED_OCR_LANG_IDS:
        allowed = ", ".join(item["id"] for item in ALLOWED_OCR_LANGS)
        raise ValidationError(
            f"Unsupported OCR language. Allowed values: {allowed}.",
            code="VALIDATION_ERROR",
        )
    return cleaned


@contextmanager
def ocr_language(lang: str | None) -> Iterator[str]:
    """Bind a validated OCR language code to the current request context."""
    validated = validate_ocr_lang(lang)
    token = _active_ocr_lang.set(validated)
    try:
        yield validated
    finally:
        _active_ocr_lang.reset(token)


def get_ocr_lang() -> str:
    """Return the active OCR language code for the current request context."""
    return _active_ocr_lang.get()


def get_ocr_languages_payload() -> list[dict[str, str]]:
    """Return public OCR language options for GET /formats."""
    return [dict(item) for item in ALLOWED_OCR_LANGS]


def validate_max_dim(raw: str | None) -> int | None:
    """Validate an optional max pixel dimension (100..4096) for image outputs."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if not re.fullmatch(r"\d+", cleaned):
        raise ValidationError(
            f"max_dim must be an integer between {MIN_IMAGE_MAX_DIM} and {MAX_IMAGE_MAX_DIM}.",
            code="VALIDATION_ERROR",
        )
    value = int(cleaned)
    if value < MIN_IMAGE_MAX_DIM or value > MAX_IMAGE_MAX_DIM:
        raise ValidationError(
            f"max_dim must be an integer between {MIN_IMAGE_MAX_DIM} and {MAX_IMAGE_MAX_DIM}.",
            code="VALIDATION_ERROR",
        )
    return value


@contextmanager
def image_max_dim(max_dim: int | None) -> Iterator[int | None]:
    """Bind an optional validated max pixel dimension to the request context."""
    validated = validate_max_dim(str(max_dim)) if max_dim is not None else None
    token = _active_max_dim.set(validated)
    try:
        yield validated
    finally:
        _active_max_dim.reset(token)


def get_image_max_dim() -> int | None:
    """Return the active max pixel dimension override, if any."""
    return _active_max_dim.get()


def get_image_max_dim_payload() -> dict[str, int]:
    """Return public max_dim bounds for GET /formats."""
    return {
        "min": MIN_IMAGE_MAX_DIM,
        "max": MAX_IMAGE_MAX_DIM,
    }


ALLOWED_PDF_ROTATIONS: frozenset[int] = frozenset({90, 180, 270})


def validate_pdf_rotation(raw: str | None) -> int | None:
    """Validate an optional clockwise PDF rotation angle (90, 180, or 270)."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if not re.fullmatch(r"\d+", cleaned):
        raise ValidationError(
            "rotate must be one of 90, 180, or 270 degrees.",
            code="VALIDATION_ERROR",
        )
    value = int(cleaned)
    if value not in ALLOWED_PDF_ROTATIONS:
        raise ValidationError(
            "rotate must be one of 90, 180, or 270 degrees.",
            code="VALIDATION_ERROR",
        )
    return value


@contextmanager
def conversion_warnings_context() -> Iterator[list[dict[str, Any]]]:
    """Collect structured warnings emitted during a conversion execution."""
    bucket: list[dict[str, Any]] = []
    token = _active_warnings.set(bucket)
    try:
        yield bucket
    finally:
        _active_warnings.reset(token)


def add_conversion_warning(
    code: str,
    message: str,
    *,
    severity: str = "warning",
    editable: bool | None = None,
    fallback_used: bool = False,
) -> dict[str, Any]:
    """Append a structured warning to the active conversion context, if any."""
    entry: dict[str, Any] = {
        "code": code,
        "message": message,
        "severity": severity,
        "fallback_used": fallback_used,
    }
    if editable is not None:
        entry["editable"] = editable
    bucket = _active_warnings.get()
    if bucket is not None:
        bucket.append(entry)
    return entry


def get_conversion_warnings() -> list[dict[str, Any]]:
    """Return a copy of warnings collected in the active conversion context."""
    bucket = _active_warnings.get()
    if not bucket:
        return []
    return [dict(item) for item in bucket]


def has_active_warnings_context() -> bool:
    """Return True when a conversion warning collector is already bound."""
    return _active_warnings.get() is not None


ALLOWED_FORMULA_MODES: frozenset[str] = frozenset({"values", "formulas"})
ALLOWED_COMPRESS_LEVELS: frozenset[str] = frozenset({"low", "balanced", "high"})

_active_ocr_preprocess: ContextVar[bool] = ContextVar(
    "active_ocr_preprocess", default=False
)
_active_ocr_auto_orient: ContextVar[bool] = ContextVar(
    "active_ocr_auto_orient", default=False
)
_active_sheet_name: ContextVar[str | None] = ContextVar(
    "active_sheet_name", default=None
)
_active_csv_delimiter: ContextVar[str | None] = ContextVar(
    "active_csv_delimiter", default=None
)
_active_formula_mode: ContextVar[str] = ContextVar(
    "active_formula_mode", default="values"
)


def validate_formula_mode(raw: str | None) -> str:
    """Validate optional XLSX formula handling mode ('values' or 'formulas')."""
    if raw is None or not raw.strip():
        return "values"
    cleaned = raw.strip().lower()
    if cleaned not in ALLOWED_FORMULA_MODES:
        raise ValidationError(
            "Unsupported formula_mode. Allowed values: values, formulas.",
            code="VALIDATION_ERROR",
        )
    return cleaned


def validate_compress_level(raw: str | None) -> str:
    """Validate optional PDF compression preset ('low', 'balanced', 'high')."""
    if raw is None or not raw.strip():
        return "balanced"
    cleaned = raw.strip().lower()
    if cleaned not in ALLOWED_COMPRESS_LEVELS:
        raise ValidationError(
            "Unsupported compression level. Allowed values: low, balanced, high.",
            code="VALIDATION_ERROR",
        )
    return cleaned


def validate_sheet_name(raw: str | None) -> str | None:
    """Validate optional worksheet selector string."""
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    if len(cleaned) > 64:
        raise ValidationError(
            "Worksheet selector exceeds maximum length (64 chars).",
            code="VALIDATION_ERROR",
        )
    return cleaned


@contextmanager
def ocr_preprocessing(enabled: bool) -> Iterator[bool]:
    token = _active_ocr_preprocess.set(bool(enabled))
    try:
        yield bool(enabled)
    finally:
        _active_ocr_preprocess.reset(token)


def get_ocr_preprocess() -> bool:
    return _active_ocr_preprocess.get()


@contextmanager
def ocr_auto_orient(enabled: bool) -> Iterator[bool]:
    token = _active_ocr_auto_orient.set(bool(enabled))
    try:
        yield bool(enabled)
    finally:
        _active_ocr_auto_orient.reset(token)


def get_ocr_auto_orient() -> bool:
    return _active_ocr_auto_orient.get()


@contextmanager
def spreadsheet_options(
    *,
    sheet: str | None = None,
    delimiter: str | None = None,
    formula_mode: str = "values",
) -> Iterator[None]:
    """Bind worksheet, CSV delimiter, and formula mode to the active context."""
    t_sheet = _active_sheet_name.set(validate_sheet_name(sheet))
    t_delim = _active_csv_delimiter.set(delimiter)
    t_formula = _active_formula_mode.set(validate_formula_mode(formula_mode))
    try:
        yield
    finally:
        _active_formula_mode.reset(t_formula)
        _active_csv_delimiter.reset(t_delim)
        _active_sheet_name.reset(t_sheet)


def get_sheet_name() -> str | None:
    return _active_sheet_name.get()


def get_csv_delimiter() -> str | None:
    return _active_csv_delimiter.get()


def get_formula_mode() -> str:
    return _active_formula_mode.get()
