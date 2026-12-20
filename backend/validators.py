from io import BytesIO
import zipfile
from PIL import Image
from pypdf import PdfReader

# Guard against decompression bombs and free-tier OOM crashes
Image.MAX_IMAGE_PIXELS = 25_000_000
MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB per file
MAX_BATCH_FILES = 5
MAX_PDF_PAGES = 30

SUPPORTED_FORMATS = {"png", "jpeg", "pdf", "docx", "pptx", "txt"}


class ValidationError(ValueError):
    """Raised when an uploaded file fails format, size, or content checks."""


def normalize_ext(ext: str) -> str:
    ext = ext.lower().strip().lstrip(".")
    return "jpeg" if ext == "jpg" else ext


def validate_file_content(file_bytes: bytes, declared_ext: str) -> str:
    """Verify actual file magic bytes/structure match the declared format."""
    ext = normalize_ext(declared_ext)
    if ext not in SUPPORTED_FORMATS:
        raise ValidationError(f"Unsupported file format: {ext}")

    if not file_bytes:
        raise ValidationError("Uploaded file is empty.")

    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise ValidationError("File exceeds the 15 MB size limit.")

    if ext == "pdf":
        if not file_bytes.startswith(b"%PDF-"):
            raise ValidationError("File content is not a valid PDF.")
        try:
            reader = PdfReader(BytesIO(file_bytes))
            if len(reader.pages) > MAX_PDF_PAGES:
                raise ValidationError(
                    f"PDF exceeds the {MAX_PDF_PAGES}-page limit."
                )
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