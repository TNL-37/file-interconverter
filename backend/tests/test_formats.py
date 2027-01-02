from io import BytesIO

from PIL import Image
import pytest

import app as app_module
from config import Config
from converters import DISPATCH_TABLE, ConverterSpec


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (16, 16), color=(10, 20, 30)).save(buf, format="PNG")
    return buf.getvalue()


def test_formats_endpoint_returns_matrix_and_limits(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    body = resp.get_json()
    core_formats = {"png", "jpeg", "pdf", "docx", "pptx", "txt"}
    assert core_formats <= set(body["formats"])
    assert len(body["matrix"]) == len(DISPATCH_TABLE)
    assert len(body["matrix"]) >= 36
    by_pair = {(row["source"], row["target"]): row for row in body["matrix"]}
    assert by_pair[("pdf", "pptx")]["lossy"] is True
    assert by_pair[("pdf", "pptx")]["warning"]
    assert by_pair[("docx", "pdf")]["engine"] == "libreoffice"
    for key in (
        "max_file_size_bytes",
        "max_file_size_mb",
        "max_pdf_pages",
        "max_batch_files",
        "max_image_pixels",
    ):
        assert isinstance(body["limits"][key], int)
        assert body["limits"][key] > 0
    assert isinstance(body["features"], dict)


def test_registry_entries_are_converter_specs():
    core = ("png", "jpeg", "pdf", "docx", "pptx", "txt")
    assert len(DISPATCH_TABLE) >= 36
    for src in core:
        for tgt in core:
            assert (src, tgt) in DISPATCH_TABLE
    for spec in DISPATCH_TABLE.values():
        assert isinstance(spec, ConverterSpec)
        assert isinstance(spec.engine, str) and spec.engine
        assert isinstance(spec.lossy, bool)
        assert callable(spec.handler)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("../../secret.pdf", "secret.pdf"),
        ("folder\\sub\\note.txt", "note.txt"),
        ("a\r\nb.txt", "a_b.txt"),
        ('bad"name;x.png', "bad_name_x.png"),
        ("...png", "output.png"),
    ],
)
def test_sanitize_download_filename(raw, expected):
    assert app_module.sanitize_download_filename(raw) == expected


def test_build_response_sets_safety_headers(client):
    resp = client.post(
        "/convert",
        data={
            "file": (BytesIO(_make_png()), "../../evil;name.png"),
            "target_format": "jpeg",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.headers.get("Cache-Control") == "no-store"
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    cd = resp.headers.get("Content-Disposition", "")
    assert "attachment;" in cd
    assert 'filename="evil_name.jpeg"' in cd
    assert ".." not in cd and "\r" not in cd and "\n" not in cd


def test_config_reads_env_overrides(monkeypatch):
    monkeypatch.setenv("MAX_FILE_SIZE_MB", "10")
    monkeypatch.setenv("MAX_PDF_PAGES", "12")
    monkeypatch.setenv("FEATURE_OCR", "0")
    cfg = Config.from_env()
    assert cfg.max_file_size_mb == 10
    assert cfg.max_file_size_bytes == 10 * 1024 * 1024
    assert cfg.max_pdf_pages == 12
    assert cfg.feature_ocr is False
