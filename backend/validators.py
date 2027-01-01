"""Upload content validation, zip-bomb protection, and format helpers."""

from __future__ import annotations

from io import BytesIO
import json
import re
import stat
import struct
import zipfile
import zlib

from PIL import Image
from pypdf import PdfReader, PdfWriter

from config import settings

# Guard against decompression bombs and free-tier OOM crashes.
Image.MAX_IMAGE_PIXELS = settings.max_image_pixels
MAX_FILE_SIZE_BYTES = settings.max_file_size_bytes
MAX_BATCH_FILES = settings.max_batch_files
MAX_PDF_PAGES = settings.max_pdf_pages
MAX_PDF_PASSWORD_LENGTH = 1024
SUPPORTED_FORMATS = set(settings.supported_formats)

OOXML_REQUIRED_PREFIX: dict[str, str] = {
    "docx": "word/",
    "pptx": "ppt/",
    "xlsx": "xl/",
}
_NESTED_ARCHIVE_EXTENSIONS = (
    ".zip",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".tbz2",
    ".xz",
    ".txz",
    ".7z",
    ".rar",
    ".jar",
    ".war",
    ".docx",
    ".pptx",
    ".xlsx",
    ".epub",
    ".odt",
    ".odp",
    ".ods",
    ".apk",
)
_NESTED_ARCHIVE_MAGICS = (
    b"PK\x03\x04",
    b"PK\x05\x06",
    b"\x1f\x8b",
    b"Rar!\x1a\x07",
    b"7z\xbc\xaf\x27\x1c",
)
# Skip ratio checks on tiny XML metadata parts that naturally deflate >100:1.
_MIN_RATIO_CHECK_BYTES = 64 * 1024
_READ_CHUNK_BYTES = 64 * 1024
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


def _unlock_pdf_reader(reader: PdfReader, password: str | None) -> None:
    """Decrypt an encrypted PdfReader in place or raise a catalog ValidationError."""
    if not reader.is_encrypted:
        return
    if password is not None and len(password) > MAX_PDF_PASSWORD_LENGTH:
        raise ValidationError(
            "The provided PDF password is invalid.",
            code="PDF_PASSWORD_INVALID",
        )
    if password is None or password == "":
        if not reader.decrypt(""):
            raise ValidationError(
                "This PDF is password-protected.",
                code="PDF_PASSWORD_REQUIRED",
            )
    elif not reader.decrypt(password):
        raise ValidationError(
            "The provided PDF password is invalid.",
            code="PDF_PASSWORD_INVALID",
        )


def decrypt_pdf_if_encrypted(
    file_bytes: bytes, *, password: str | None = None
) -> bytes:
    """Return decrypted PDF bytes when encrypted; otherwise return input unchanged."""
    try:
        reader = PdfReader(BytesIO(file_bytes))
        if not reader.is_encrypted:
            return file_bytes
        _unlock_pdf_reader(reader, password)
        writer = PdfWriter()
        writer.clone_document_from_reader(reader)
        out = BytesIO()
        writer.write(out)
        return out.getvalue()
    except ValidationError:
        raise
    except NotImplementedError as exc:
        raise ValidationError(
            "This PDF uses an unsupported encryption method.",
            code="CONTENT_MISMATCH",
        ) from exc
    except Exception as exc:
        raise ValidationError(
            "Corrupted or unreadable PDF file.",
            code="CONTENT_MISMATCH",
        ) from exc


class ValidationError(ValueError):
    """Raised when an uploaded file fails format, size, or content checks."""

    def __init__(self, message: str, code: str = "VALIDATION_ERROR") -> None:
        super().__init__(message)
        self.code = code


def normalize_ext(ext: str) -> str:
    """Normalize a file extension string to its canonical lowercase form."""
    normalized = ext.lower().strip().lstrip(".")
    aliases = {"jpg": "jpeg", "tif": "tiff", "markdown": "md", "htm": "html"}
    return aliases.get(normalized, normalized)


def _reject_raw_zip_null_bytes(file_bytes: bytes) -> None:
    """Reject ZIP archives containing raw null bytes in entry filenames.

    Python's zipfile.ZipInfo truncates filenames at the first null byte, so
    inspect the raw central directory and local file headers directly.
    """
    eocd = file_bytes.rfind(b"PK\x05\x06")
    if eocd == -1 or eocd + 22 > len(file_bytes):
        return
    _, _, _, _, total_entries, cd_size, cd_offset, _ = struct.unpack_from(
        "<4sHHHHIIH", file_bytes, eocd
    )
    if (
        total_entries == 0xFFFF
        or cd_size == 0xFFFFFFFF
        or cd_offset == 0xFFFFFFFF
        or cd_offset + cd_size > eocd
    ):
        return

    pos = cd_offset
    cd_end = cd_offset + cd_size
    while pos + 46 <= cd_end:
        if file_bytes[pos : pos + 4] != b"PK\x01\x02":
            break
        fname_len, extra_len, comment_len = struct.unpack_from(
            "<HHH", file_bytes, pos + 28
        )
        local_off = struct.unpack_from("<I", file_bytes, pos + 42)[0]
        fname_start = pos + 46
        fname_end = fname_start + fname_len
        if fname_end > cd_end:
            break
        if b"\x00" in file_bytes[fname_start:fname_end]:
            raise ValidationError(
                "Archive contains unsafe path names.",
                code="ZIP_BOMB",
            )
        if local_off + 30 <= len(file_bytes) and (
            file_bytes[local_off : local_off + 4] == b"PK\x03\x04"
        ):
            lh_fname_len = struct.unpack_from("<H", file_bytes, local_off + 26)[0]
            lh_start = local_off + 30
            lh_end = lh_start + lh_fname_len
            if lh_end <= len(file_bytes) and b"\x00" in file_bytes[lh_start:lh_end]:
                raise ValidationError(
                    "Archive contains unsafe path names.",
                    code="ZIP_BOMB",
                )
        pos = fname_end + extra_len + comment_len


def _is_unsafe_zip_path(name: str) -> bool:
    """Return True if a ZIP entry name contains traversal, roots, or null bytes."""
    if "\x00" in name:
        return True
    if name.startswith(("/", "\\")):
        return True
    if _DRIVE_PREFIX_RE.match(name):
        return True
    parts = re.split(r"[/\\]", name)
    return ".." in parts


def _is_nested_archive_name(name: str) -> bool:
    """Return True if a ZIP entry filename has a nested archive extension."""
    lower = name.lower()
    return any(lower.endswith(ext) for ext in _NESTED_ARCHIVE_EXTENSIONS)


def validate_zip_archive(
    file_bytes: bytes,
    required_prefix: str | None = None,
    *,
    label: str = "archive",
    max_entries: int | None = None,
    max_uncompressed_bytes: int | None = None,
    max_compression_ratio: int | None = None,
) -> list[str]:
    """Inspect a ZIP/OOXML archive for bombs, nested archives, and unsafe paths.

    Streams every non-directory member in bounded chunks so spoofed ZipInfo
    headers cannot bypass uncompressed-size or compression-ratio limits.
    """
    entry_limit = max_entries if max_entries is not None else settings.max_zip_entries
    uncompressed_limit = (
        max_uncompressed_bytes
        if max_uncompressed_bytes is not None
        else settings.max_zip_uncompressed_bytes
    )
    ratio_limit = (
        max_compression_ratio
        if max_compression_ratio is not None
        else settings.max_zip_compression_ratio
    )

    if not zipfile.is_zipfile(BytesIO(file_bytes)):
        raise ValidationError(
            f"File content is not a valid {label} archive.",
            code="CONTENT_MISMATCH",
        )

    _reject_raw_zip_null_bytes(file_bytes)

    try:
        with zipfile.ZipFile(BytesIO(file_bytes)) as zf:
            infos = zf.infolist()
            if len(infos) > entry_limit:
                raise ValidationError(
                    f"Archive exceeds the maximum entry count ({entry_limit}).",
                    code="ZIP_BOMB",
                )

            declared_total = 0
            actual_total = 0
            names: list[str] = []

            for info in infos:
                name = info.filename
                names.append(name)

                if _is_unsafe_zip_path(name):
                    raise ValidationError(
                        "Archive contains unsafe path names.",
                        code="ZIP_BOMB",
                    )

                mode = (info.external_attr >> 16) & 0o170000
                if mode == stat.S_IFLNK:
                    raise ValidationError(
                        "Archive contains disallowed symbolic links.",
                        code="ZIP_BOMB",
                    )

                if info.is_dir():
                    continue

                if info.flag_bits & 0x1:
                    raise ValidationError(
                        "Archive contains encrypted entries.",
                        code="ZIP_BOMB",
                    )

                if _is_nested_archive_name(name):
                    raise ValidationError(
                        "Nested archives are not allowed.",
                        code="ZIP_BOMB",
                    )

                if info.file_size < 0 or info.compress_size < 0:
                    raise ValidationError(
                        "Archive contains invalid entry sizes.",
                        code="ZIP_BOMB",
                    )

                declared_total += info.file_size
                if declared_total > uncompressed_limit:
                    raise ValidationError(
                        "Archive uncompressed size exceeds safety limits.",
                        code="ZIP_BOMB",
                    )

                if info.file_size >= _MIN_RATIO_CHECK_BYTES and (
                    info.compress_size == 0
                    or (info.file_size / info.compress_size) > ratio_limit
                ):
                    raise ValidationError(
                        "Archive entry compression ratio exceeds safety limits.",
                        code="ZIP_BOMB",
                    )

                # Stream-read entries to guard against spoofed ZipInfo headers
                # and renamed nested archives.
                entry_actual = 0
                checked_magic = False
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        if not checked_magic:
                            checked_magic = True
                            if chunk.startswith(_NESTED_ARCHIVE_MAGICS):
                                raise ValidationError(
                                    "Nested archives are not allowed.",
                                    code="ZIP_BOMB",
                                )
                        entry_actual += len(chunk)
                        actual_total += len(chunk)
                        if actual_total > uncompressed_limit:
                            raise ValidationError(
                                "Archive uncompressed size exceeds safety limits.",
                                code="ZIP_BOMB",
                            )
                        if entry_actual >= _MIN_RATIO_CHECK_BYTES and (
                            info.compress_size == 0
                            or (entry_actual / info.compress_size) > ratio_limit
                        ):
                            raise ValidationError(
                                "Archive entry compression ratio exceeds safety limits.",
                                code="ZIP_BOMB",
                            )
    except ValidationError:
        raise
    except (
        zipfile.BadZipFile,
        zlib.error,
        RuntimeError,
        NotImplementedError,
        OSError,
    ) as exc:
        raise ValidationError(
            f"Corrupted or unsupported {label} archive.",
            code="CONTENT_MISMATCH",
        ) from exc

    if required_prefix and not any(name.startswith(required_prefix) for name in names):
        raise ValidationError(
            f"File structure does not match {label}.",
            code="CONTENT_MISMATCH",
        )
    return names


def validate_file_content(
    file_bytes: bytes, declared_ext: str, *, password: str | None = None
) -> str:
    """Verify actual file magic bytes and structure match the declared format."""
    ext = normalize_ext(declared_ext)
    if ext not in SUPPORTED_FORMATS:
        raise ValidationError("Unsupported file format.", code="UNSUPPORTED_FORMAT")

    if not file_bytes:
        raise ValidationError("Uploaded file is empty.", code="CONTENT_MISMATCH")

    if len(file_bytes) > MAX_FILE_SIZE_BYTES:
        raise ValidationError(
            f"File exceeds the {settings.max_file_size_mb} MB size limit.",
            code="FILE_TOO_LARGE",
        )

    if ext == "pdf":
        if not file_bytes.startswith(b"%PDF-"):
            raise ValidationError(
                "File content is not a valid PDF.", code="CONTENT_MISMATCH"
            )
        try:
            reader = PdfReader(BytesIO(file_bytes))
            _unlock_pdf_reader(reader, password)
            if len(reader.pages) > MAX_PDF_PAGES:
                raise ValidationError(
                    f"PDF exceeds the {MAX_PDF_PAGES}-page limit.",
                    code="TOO_MANY_PAGES",
                )
        except ValidationError:
            raise
        except Exception as exc:
            raise ValidationError(
                "Corrupted or unreadable PDF file.", code="CONTENT_MISMATCH"
            ) from exc

    elif ext in ("png", "jpeg", "webp", "avif", "bmp", "tiff", "heic", "heif", "ico"):
        if ext == "png" and not file_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValidationError(
                "File content is not a valid PNG image.", code="CONTENT_MISMATCH"
            )
        if ext == "jpeg" and not file_bytes.startswith(b"\xff\xd8\xff"):
            raise ValidationError(
                "File content is not a valid JPEG image.", code="CONTENT_MISMATCH"
            )
        if ext == "webp" and not (
            len(file_bytes) >= 12
            and file_bytes[:4] == b"RIFF"
            and file_bytes[8:12] == b"WEBP"
        ):
            raise ValidationError(
                "File content is not a valid WebP image.", code="CONTENT_MISMATCH"
            )
        if ext == "avif" and not (
            len(file_bytes) >= 12
            and file_bytes[4:8] == b"ftyp"
            and file_bytes[8:12] in (b"avif", b"avis", b"mif1", b"msf1")
        ):
            raise ValidationError(
                "File content is not a valid AVIF image.", code="CONTENT_MISMATCH"
            )
        if ext in ("heic", "heif") and not (
            len(file_bytes) >= 12
            and file_bytes[4:8] == b"ftyp"
            and file_bytes[8:12]
            in (
                b"heic",
                b"heix",
                b"hevc",
                b"hevx",
                b"heim",
                b"heis",
                b"hevm",
                b"hevs",
                b"mif1",
                b"msf1",
            )
        ):
            raise ValidationError(
                f"File content is not a valid {ext.upper()} image.",
                code="CONTENT_MISMATCH",
            )
        if ext == "ico" and file_bytes[:4] != b"\x00\x00\x01\x00":
            raise ValidationError(
                "File content is not a valid ICO icon.", code="CONTENT_MISMATCH"
            )
        if ext == "bmp" and not file_bytes.startswith(b"BM"):
            raise ValidationError(
                "File content is not a valid BMP image.", code="CONTENT_MISMATCH"
            )
        if ext == "tiff" and file_bytes[:4] not in (
            b"II*\x00",
            b"MM\x00*",
            b"II+\x00",
            b"MM\x00+",
        ):
            raise ValidationError(
                "File content is not a valid TIFF image.", code="CONTENT_MISMATCH"
            )
        if ext in ("heic", "heif"):
            try:
                import pillow_heif

                pillow_heif.register_heif_opener()
            except Exception as exc:
                raise ValidationError(
                    "HEIC/HEIF codec is not available on this server.",
                    code="UNSUPPORTED_FORMAT",
                ) from exc
        try:
            with Image.open(BytesIO(file_bytes)) as img:
                img.verify()
        except Image.DecompressionBombError as exc:
            raise ValidationError(
                "Image dimensions exceed safety limits.", code="CONTENT_MISMATCH"
            ) from exc
        except Exception as exc:
            raise ValidationError(
                f"Corrupted {ext.upper()} image.", code="CONTENT_MISMATCH"
            ) from exc

    elif ext in OOXML_REQUIRED_PREFIX:
        validate_zip_archive(
            file_bytes,
            required_prefix=OOXML_REQUIRED_PREFIX[ext],
            label=ext.upper(),
        )

    elif ext in ("txt", "md", "html", "csv"):
        if b"\x00" in file_bytes[:4096]:
            raise ValidationError(
                f"Binary file uploaded with .{ext} extension.", code="CONTENT_MISMATCH"
            )

    elif ext == "json":
        if b"\x00" in file_bytes[:4096]:
            raise ValidationError(
                "Binary file uploaded with .json extension.", code="CONTENT_MISMATCH"
            )
        try:
            decoded = file_bytes.decode("utf-8-sig")
            json.loads(decoded)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise ValidationError(
                "File content is not valid UTF-8 JSON.", code="CONTENT_MISMATCH"
            ) from exc

    return ext
