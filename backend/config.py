"""Centralized configuration and environment settings for the backend API."""

from __future__ import annotations

from dataclasses import dataclass
import os

DEFAULT_ALLOWED_ORIGINS = (
    "https://file-interconverter.vercel.app,"
    "http://localhost:5173,"
    "http://localhost:3000,"
    "http://127.0.0.1:5500"
)
BASE_SUPPORTED_FORMATS: tuple[str, ...] = (
    "png",
    "jpeg",
    "webp",
    "avif",
    "bmp",
    "tiff",
    "pdf",
    "docx",
    "pptx",
    "txt",
    "md",
    "html",
    "xlsx",
    "csv",
    "json",
    "ico",
)


def detect_supported_formats() -> tuple[str, ...]:
    """Return supported formats including optional codecs only when importable."""
    formats = list(BASE_SUPPORTED_FORMATS)
    try:
        import pillow_heif  # noqa: F401

        formats.extend(["heic", "heif"])
    except Exception:
        pass
    return tuple(formats)


DEFAULT_SUPPORTED_FORMATS: tuple[str, ...] = detect_supported_formats()


def _env_int(name: str, default: int, min_value: int = 0) -> int:
    """Read an integer environment variable with a fallback and lower bound."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(min_value, int(raw.strip()))
    except ValueError:
        return default


def _env_float(name: str, default: float, min_value: float = 0.0) -> float:
    """Read a floating-point environment variable with a fallback and lower bound."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(min_value, float(raw.strip()))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    """Read a boolean environment variable (1/true/yes/on vs 0/false/no/off)."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    return default


def _env_str(name: str, default: str) -> str:
    """Read a string environment variable with a fallback when empty."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip()


def _env_list(name: str, default_csv: str) -> tuple[str, ...]:
    """Read a comma-separated environment variable into a tuple of non-empty items."""
    raw = os.environ.get(name, default_csv)
    return tuple(item.strip() for item in raw.split(",") if item.strip())


@dataclass(frozen=True)
class Config:
    """Immutable application configuration populated from environment variables."""

    supported_formats: tuple[str, ...]
    max_file_size_mb: int
    max_batch_files: int
    max_batch_total_mb: int
    max_request_overhead_mb: int
    max_pdf_pages: int
    max_image_pixels: int
    max_rendered_pixels: int
    max_spreadsheet_rows: int
    max_spreadsheet_cols: int
    max_spreadsheet_sheets: int
    max_spreadsheet_cells: int
    max_image_frames: int
    queue_mode: str
    redis_url: str
    queue_name: str
    queue_max_workers: int
    queue_job_ttl_sec: int
    queue_max_retries: int
    queue_max_jobs: int
    max_zip_entries: int
    max_zip_uncompressed_mb: int
    max_zip_compression_ratio: int
    libreoffice_timeout_sec: int
    libreoffice_cpu_limit_sec: int
    libreoffice_memory_limit_mb: int
    libreoffice_acquire_timeout_sec: float
    libreoffice_retry_after_sec: int
    batch_budget_sec: int
    merge_budget_sec: int
    max_concurrent_libreoffice: int
    pdf_render_scale: float
    max_txt_slides: int
    allowed_origins: tuple[str, ...]
    trusted_proxy_count: int
    ratelimit_storage_uri: str
    ratelimit_default: str
    ratelimit_convert: str
    ratelimit_batch: str
    ratelimit_merge: str
    ratelimit_formats: str
    feature_ocr: bool
    feature_libreoffice: bool
    feature_pdf2docx: bool
    flask_debug: bool
    port: int

    @property
    def max_file_size_bytes(self) -> int:
        """Maximum allowed upload size for a single file in bytes."""
        return self.max_file_size_mb * 1024 * 1024

    @property
    def max_batch_total_bytes(self) -> int:
        """Maximum combined upload size allowed for a batch or merge request."""
        return self.max_batch_total_mb * 1024 * 1024

    @property
    def max_content_length_bytes(self) -> int:
        """Maximum allowed HTTP request payload size in bytes."""
        payload_cap = max(self.max_file_size_bytes, self.max_batch_total_bytes)
        return payload_cap + self.max_request_overhead_mb * 1024 * 1024

    @property
    def max_zip_uncompressed_bytes(self) -> int:
        """Maximum total uncompressed size allowed for OOXML archives."""
        return self.max_zip_uncompressed_mb * 1024 * 1024

    def public_limits(self) -> dict[str, int]:
        """Return safe public limit values exposed to the frontend via /formats."""
        return {
            "max_file_size_bytes": self.max_file_size_bytes,
            "max_file_size_mb": self.max_file_size_mb,
            "max_pdf_pages": self.max_pdf_pages,
            "max_batch_files": self.max_batch_files,
            "max_batch_total_bytes": self.max_batch_total_bytes,
            "max_batch_total_mb": self.max_batch_total_mb,
            "max_image_pixels": self.max_image_pixels,
            "max_rendered_pixels": self.max_rendered_pixels,
            "max_spreadsheet_rows": self.max_spreadsheet_rows,
            "max_spreadsheet_cols": self.max_spreadsheet_cols,
            "max_spreadsheet_sheets": self.max_spreadsheet_sheets,
            "max_spreadsheet_cells": self.max_spreadsheet_cells,
            "max_image_frames": self.max_image_frames,
        }

    def feature_flags(self) -> dict[str, bool]:
        """Return public runtime feature-flag states."""
        return {
            "ocr": self.feature_ocr,
            "libreoffice": self.feature_libreoffice,
            "pdf2docx": self.feature_pdf2docx,
            "async_queue": self.queue_mode in ("local", "redis"),
        }

    @classmethod
    def from_env(cls) -> Config:
        """Build a Config snapshot from current environment variables."""
        return cls(
            supported_formats=detect_supported_formats(),
            max_file_size_mb=_env_int("MAX_FILE_SIZE_MB", 15, min_value=1),
            max_batch_files=_env_int("MAX_BATCH_FILES", 5, min_value=1),
            max_batch_total_mb=_env_int("MAX_BATCH_TOTAL_MB", 50, min_value=1),
            max_request_overhead_mb=_env_int("MAX_REQUEST_OVERHEAD_MB", 5, min_value=1),
            max_pdf_pages=_env_int("MAX_PDF_PAGES", 30, min_value=1),
            max_image_pixels=_env_int("MAX_IMAGE_PIXELS", 25_000_000, min_value=1000),
            max_rendered_pixels=_env_int(
                "MAX_RENDERED_PIXELS", 180_000_000, min_value=1000
            ),
            max_spreadsheet_rows=_env_int("MAX_SPREADSHEET_ROWS", 50_000, min_value=1),
            max_spreadsheet_cols=_env_int("MAX_SPREADSHEET_COLS", 256, min_value=1),
            max_spreadsheet_sheets=_env_int("MAX_SPREADSHEET_SHEETS", 25, min_value=1),
            max_spreadsheet_cells=_env_int(
                "MAX_SPREADSHEET_CELLS", 250_000, min_value=100
            ),
            max_image_frames=_env_int("MAX_IMAGE_FRAMES", 30, min_value=1),
            queue_mode=_env_str("QUEUE_MODE", "off").lower(),
            redis_url=_env_str("REDIS_URL", ""),
            queue_name=_env_str("QUEUE_NAME", "fi-conversions"),
            queue_max_workers=_env_int("QUEUE_MAX_WORKERS", 2, min_value=1),
            queue_job_ttl_sec=_env_int("QUEUE_JOB_TTL_SEC", 900, min_value=30),
            queue_max_retries=_env_int("QUEUE_MAX_RETRIES", 2, min_value=0),
            queue_max_jobs=_env_int("QUEUE_MAX_JOBS", 100, min_value=1),
            max_zip_entries=_env_int("MAX_ZIP_ENTRIES", 2000, min_value=10),
            max_zip_uncompressed_mb=_env_int(
                "MAX_ZIP_UNCOMPRESSED_MB", 200, min_value=1
            ),
            max_zip_compression_ratio=_env_int(
                "MAX_ZIP_COMPRESSION_RATIO", 100, min_value=1
            ),
            libreoffice_timeout_sec=_env_int(
                "LIBREOFFICE_TIMEOUT_SEC", 90, min_value=5
            ),
            libreoffice_cpu_limit_sec=_env_int(
                "LIBREOFFICE_CPU_LIMIT_SEC", 90, min_value=1
            ),
            libreoffice_memory_limit_mb=_env_int(
                "LIBREOFFICE_MEMORY_LIMIT_MB", 1024, min_value=0
            ),
            libreoffice_acquire_timeout_sec=_env_float(
                "LIBREOFFICE_ACQUIRE_TIMEOUT_SEC", 5.0, min_value=0.0
            ),
            libreoffice_retry_after_sec=_env_int(
                "LIBREOFFICE_RETRY_AFTER_SEC", 10, min_value=1
            ),
            batch_budget_sec=_env_int("BATCH_BUDGET_SEC", 100, min_value=1),
            merge_budget_sec=_env_int("MERGE_BUDGET_SEC", 100, min_value=1),
            max_concurrent_libreoffice=_env_int(
                "MAX_CONCURRENT_LIBREOFFICE", 1, min_value=1
            ),
            pdf_render_scale=_env_float("PDF_RENDER_SCALE", 2.0, min_value=0.5),
            max_txt_slides=_env_int("MAX_TXT_SLIDES", 100, min_value=1),
            allowed_origins=_env_list("ALLOWED_ORIGINS", DEFAULT_ALLOWED_ORIGINS),
            trusted_proxy_count=_env_int("TRUSTED_PROXY_COUNT", 1, min_value=0),
            ratelimit_storage_uri=_env_str("RATELIMIT_STORAGE_URI", "memory://"),
            ratelimit_default=_env_str("RATELIMIT_DEFAULT", "120 per hour"),
            ratelimit_convert=_env_str("RATELIMIT_CONVERT", "20 per minute"),
            ratelimit_batch=_env_str("RATELIMIT_BATCH", "10 per minute"),
            ratelimit_merge=_env_str("RATELIMIT_MERGE", "10 per minute"),
            ratelimit_formats=_env_str("RATELIMIT_FORMATS", "60 per minute"),
            feature_ocr=_env_bool("FEATURE_OCR", True),
            feature_libreoffice=_env_bool("FEATURE_LIBREOFFICE", True),
            feature_pdf2docx=_env_bool("FEATURE_PDF2DOCX", True),
            flask_debug=_env_bool("FLASK_DEBUG", False),
            port=_env_int("PORT", 5000, min_value=1),
        )


settings = Config.from_env()
