"""Upload content validation and format normalization helpers."""

from __future__ import annotations

from io import BytesIO
import zipfile

from PIL import Image
from pypdf import PdfReader

from config import settings

# Guard against decompression bombs and free-tier OOM crashes.
Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
MAX_FILE_SIZE_BYTES = settings.max_file_size_bytes
MAX_BATCH_FILES = settings.max_batch_files
MAX_PDF_PAGES = settings.max_pdf_pages
SUPPORTED_FORMATS = set(settings.supported_formats)


class ValidationError(ValueError):
    """Raised when an uploaded file fails format, size, or content checks."""


def normalize_ext(ext: str) -> str:
    """Normalize a file extension string to its canonical lowercase form."""
    normalized = ext.lower().strip().lstrip(".")
    return "jpeg" if normalized == "jpg" else normalized


def validate_file_content(file_bytes: bytes, declared_ext: str) -> str:
    """Verify actual file magic bytes and structure match the declared format."""
    ext = normalize_ext(declared_ext)
    if ext not in SUPPORTED_FORMATS:
        raise ValidationError(f"Unsupported file format: {ext}")

    if not file_bytes:
        raise ValidationError("Uploaded file is empty.")

    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise ValidationError(
            f"File exceeds the {settings.max_file_size_mb} MB size limit."
        )

    if ext == "pdf":
        if not file_bytes.startswith(b"%PDF-"):
            raise ValidationError("File content is not a valid PDF.")
        try:
            reader = PdfReader(BytesIO(file_bytes))
            if len(reader.pages) > MAX_PDF_PAGES:
                raise ValidationError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit.")
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError("Corrupted or encrypted PDF file.") from exc

    elif ext in ("png", "jpeg"):
        if ext == "png" and not file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValidationError("File content is not a valid PNG image.")
        if ext == "jpeg" and not file_bytes.startswith(b"\xff\xd8\xff"):
            raise ValidationError("File content is not a valid JPEG image.")
        try:
            with Image.open(BytesIO(file_bytes)) as img:
                img.verify()
        except Image.DecompressionBombError as exc:
            raise ValidationError("Image dimensions exceed safety limits.") from exc
        except Exception as exc:
            raise ValidationError(f"Corrupted {ext.upper()} image.") from exc

    elif ext in ("docx", "pptx"):
        if not zipfile.is_zipfile(BytesIO(file_bytes)):
            raise ValidationError(f"File content is not a valid {ext.upper()} archive.")
        required_prefix = "word/" if ext == "docx" else "ppt/"
        with zipfile.ZipFile(BytesIO(file_bytes)) as zf:
            names = zf.namelist()
            if not any(name.startswith(required_prefix) for name in names):
                raise ValidationError(f"File structure does not match {ext.upper()}.")

    elif ext == "txt":
        if b"\x00" in file_bytes[:4096]:
            raise ValidationError("Binary file uploaded with .txt extension.")

    return ext
