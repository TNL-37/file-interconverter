"""Unit tests covering edge-case error branches in validators.py."""

from __future__ import annotations

from io import BytesIO
import struct
import zipfile

from PIL import Image
import pytest

import validators

pytestmark = pytest.mark.unit


def _make_zip(entries: list[tuple[str, bytes]]) -> bytes:
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def test_decrypt_pdf_unsupported_and_corrupt_errors(monkeypatch):
    def _unsupported(_stream):
        raise NotImplementedError("unsupported encryption")

    monkeypatch.setattr(validators, "PdfReader", _unsupported)
    with pytest.raises(validators.ValidationError) as exc_unsupported:
        validators.decrypt_pdf_if_encrypted(b"%PDF-1.4\n%%EOF", password=None)
    assert exc_unsupported.value.code == "CONTENT_MISMATCH"

    def _corrupt(_stream):
        raise RuntimeError("broken xref")

    monkeypatch.setattr(validators, "PdfReader", _corrupt)
    with pytest.raises(validators.ValidationError) as exc_corrupt:
        validators.decrypt_pdf_if_encrypted(b"%PDF-1.4\n%%EOF", password=None)
    assert exc_corrupt.value.code == "CONTENT_MISMATCH"


def test_reject_raw_zip_null_bytes_edge_cases():
    # Truncated EOCD
    validators._reject_raw_zip_null_bytes(b"PK\x05\x06short")

    # ZIP64 sentinel values skipped cleanly
    zip64_eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 0, 0xFFFF, 0, 0, 0)
    validators._reject_raw_zip_null_bytes(zip64_eocd)

    # Wrong central directory entry signature breaks scan cleanly
    bad_cd = b"XXXX" + b"\x00" * 42
    bad_cd_eocd = struct.pack(
        "<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(bad_cd), 0, 0
    )
    validators._reject_raw_zip_null_bytes(bad_cd + bad_cd_eocd)

    # Truncated CD filename length exceeding CD end breaks scan cleanly
    trunc_cd = struct.pack(
        "<4sHHHHHHIIIHHHHHII",
        b"PK\x01\x02",
        20,
        20,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        100,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    trunc_eocd = struct.pack(
        "<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(trunc_cd), 0, 0
    )
    validators._reject_raw_zip_null_bytes(trunc_cd + trunc_eocd)

    # Null byte present only in local file header filename (clean CD filename)
    lh_name = b"a\x00b"
    lh = (
        struct.pack(
            "<4sHHHHHIIIHH",
            b"PK\x03\x04",
            20,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            len(lh_name),
            0,
        )
        + lh_name
    )
    cd_name = b"abc"
    cd = (
        struct.pack(
            "<4sHHHHHHIIIHHHHHII",
            b"PK\x01\x02",
            20,
            20,
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            len(cd_name),
            0,
            0,
            0,
            0,
            0,
            0,
        )
        + cd_name
    )
    eocd = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, len(cd), len(lh), 0)
    with pytest.raises(validators.ValidationError) as exc_lh:
        validators._reject_raw_zip_null_bytes(lh + cd + eocd)
    assert exc_lh.value.code == "ZIP_BOMB"


def test_is_unsafe_zip_path_null_byte():
    assert validators._is_unsafe_zip_path("word/doc\x00.xml") is True


def test_validate_zip_archive_dir_corrupt_and_missing_prefix():
    with_dir = _make_zip([("word/", b""), ("word/document.xml", b"<w:doc/>")])
    names = validators.validate_zip_archive(
        with_dir, required_prefix="word/", label="DOCX"
    )
    assert "word/document.xml" in names

    missing_prefix = _make_zip([("other/file.xml", b"<x/>")])
    with pytest.raises(validators.ValidationError) as exc_prefix:
        validators.validate_zip_archive(
            missing_prefix, required_prefix="word/", label="DOCX"
        )
    assert exc_prefix.value.code == "CONTENT_MISMATCH"

    with pytest.raises(validators.ValidationError) as exc_corrupt:
        validators.validate_zip_archive(
            b"not-a-zip-archive", required_prefix="word/", label="DOCX"
        )
    assert exc_corrupt.value.code == "CONTENT_MISMATCH"


def test_validate_file_content_edge_errors(monkeypatch):
    with pytest.raises(validators.ValidationError) as exc_empty:
        validators.validate_file_content(b"", "txt")
    assert exc_empty.value.code == "CONTENT_MISMATCH"

    with pytest.raises(validators.ValidationError) as exc_pdf:
        validators.validate_file_content(b"%PDF-1.4\nnot-really-valid", "pdf")
    assert exc_pdf.value.code == "CONTENT_MISMATCH"

    with pytest.raises(validators.ValidationError) as exc_png_magic:
        validators.validate_file_content(b"not-a-png", "png")
    assert exc_png_magic.value.code == "CONTENT_MISMATCH"

    with pytest.raises(validators.ValidationError) as exc_jpg_magic:
        validators.validate_file_content(b"not-a-jpeg", "jpeg")
    assert exc_jpg_magic.value.code == "CONTENT_MISMATCH"

    with pytest.raises(validators.ValidationError) as exc_png_corrupt:
        validators.validate_file_content(b"\x89PNG\r\n\x1a\ncorrupt", "png")
    assert exc_png_corrupt.value.code == "CONTENT_MISMATCH"

    def _bomb(_stream):
        raise Image.DecompressionBombError("too many pixels")

    monkeypatch.setattr(validators.Image, "open", _bomb)
    with pytest.raises(validators.ValidationError) as exc_bomb:
        validators.validate_file_content(b"\x89PNG\r\n\x1a\npixels", "png")
    assert exc_bomb.value.code == "CONTENT_MISMATCH"
