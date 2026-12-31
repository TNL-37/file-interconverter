"""Unit and API tests for OOXML zip-bomb protection."""

from io import BytesIO
import zipfile

from docx import Document
from pptx import Presentation
import pytest

import app as app_module
from validators import ValidationError, validate_file_content, validate_zip_archive


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_zip(
    entries: list[tuple[str, bytes]],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
    external_attrs: dict[str, int] | None = None,
) -> bytes:
    buf = BytesIO()
    attrs = external_attrs or {}
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in entries:
            info = zipfile.ZipInfo(name)
            info.compress_type = compression
            if name in attrs:
                info.external_attr = attrs[name]
            zf.writestr(info, data)
    return buf.getvalue()


def test_valid_docx_and_pptx_pass_zip_checks():
    docx_buf = BytesIO()
    doc = Document()
    doc.add_paragraph("Safe DOCX")
    doc.save(docx_buf)
    assert validate_file_content(docx_buf.getvalue(), "docx") == "docx"

    pptx_buf = BytesIO()
    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[0])
    prs.save(pptx_buf)
    assert validate_file_content(pptx_buf.getvalue(), "pptx") == "pptx"


def test_valid_xlsx_archive_passes_helper():
    xlsx_bytes = _make_zip([("xl/workbook.xml", b"<workbook/>")])
    names = validate_zip_archive(xlsx_bytes, required_prefix="xl/", label="XLSX")
    assert "xl/workbook.xml" in names


def test_api_rejects_generated_zip_bomb_ratio(client):
    # 10 MB of zero bytes deflates to ~10 KB (~1000:1 compression ratio).
    bomb = _make_zip([("word/document.xml", b"\x00" * (10 * 1024 * 1024))])
    resp = client.post(
        "/convert",
        data={
            "file": (BytesIO(bomb), "bomb.docx"),
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["error"]["code"] == "ZIP_BOMB"


def test_rejects_excessive_uncompressed_total_size():
    # Use a small cap override to avoid allocating >200 MB in memory during tests.
    payload = _make_zip(
        [
            ("word/a.xml", b"a" * 200_000),
            ("word/b.xml", b"b" * 200_000),
        ],
        compression=zipfile.ZIP_STORED,
    )
    with pytest.raises(ValidationError) as exc_info:
        validate_zip_archive(
            payload,
            required_prefix="word/",
            label="DOCX",
            max_uncompressed_bytes=300_000,
        )
    assert exc_info.value.code == "ZIP_BOMB"


def test_rejects_too_many_entries_default_limit():
    entries = [("word/document.xml", b"<doc/>")] + [
        (f"word/part_{i}.xml", b"x") for i in range(2005)
    ]
    payload = _make_zip(entries, compression=zipfile.ZIP_STORED)
    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(payload, "docx")
    assert exc_info.value.code == "ZIP_BOMB"


@pytest.mark.parametrize(
    "bad_name",
    [
        "../evil.xml",
        "word/../../escape.xml",
        "word\\..\\escape.xml",
        "/etc/passwd",
        "C:\\Windows\\win.ini",
    ],
)
def test_rejects_path_traversal_entries(bad_name):
    payload = _make_zip([("word/document.xml", b"<doc/>"), (bad_name, b"x")])
    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(payload, "docx")
    assert exc_info.value.code == "ZIP_BOMB"


@pytest.mark.parametrize(
    "nested_name",
    [
        "word/embeddings/payload.zip",
        "word/embeddings/nested.xlsx",
        "ppt/media/archive.tar.gz",
    ],
)
def test_rejects_nested_archives_by_extension(nested_name):
    payload = _make_zip([("word/document.xml", b"<doc/>"), (nested_name, b"data")])
    with pytest.raises(ValidationError) as exc_info:
        validate_zip_archive(payload, required_prefix="word/", label="DOCX")
    assert exc_info.value.code == "ZIP_BOMB"


def test_rejects_nested_zip_disguised_with_benign_extension():
    inner_zip = _make_zip([("secret.txt", b"hidden")])
    payload = _make_zip(
        [("word/document.xml", b"<doc/>"), ("word/media/blob.bin", inner_zip)]
    )
    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(payload, "docx")
    assert exc_info.value.code == "ZIP_BOMB"


def test_rejects_symlink_entry_in_archive():
    payload = _make_zip(
        [("word/document.xml", b"<doc/>"), ("word/link", b"/etc/passwd")],
        external_attrs={"word/link": 0o120777 << 16},
    )
    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(payload, "docx")
    assert exc_info.value.code == "ZIP_BOMB"


def test_rejects_corrupted_zip_with_content_mismatch():
    buf = bytearray(_make_zip([("word/document.xml", b"<doc/>")]))
    # Corrupt central directory end signature while preserving PK header.
    buf[-10:] = b"\x00" * 10
    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(bytes(buf), "docx")
    assert exc_info.value.code == "CONTENT_MISMATCH"


def test_rejects_null_byte_in_raw_zip_filename():
    payload = _make_zip([("word/document.xml", b"<doc/>"), ("word/badXname.xml", b"x")])
    raw_with_null = payload.replace(b"word/badXname.xml", b"word/bad\x00name.xml")
    assert raw_with_null.count(b"word/bad\x00name.xml") == 2
    with pytest.raises(ValidationError) as exc_info:
        validate_file_content(raw_with_null, "docx")
    assert exc_info.value.code == "ZIP_BOMB"
