"""Shared conversion mode definitions, context propagation, and notice catalogs."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from validators import ValidationError

SUPPORTED_MODES: tuple[str, ...] = ("standard", "ocr", "high_quality", "fast")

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
