"""Unit and API tests for B6 custom output_name and B7 OCR language selection."""

from __future__ import annotations

from io import BytesIO

from PIL import Image
import pytest

import app as app_module
from converters import options as options_module
from converters import text as text_module
from converters import validate_ocr_lang
from validators import ValidationError


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_png() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (16, 16), (255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_apply_custom_output_name_sanitizes_and_preserves_ext():
    fn = app_module.apply_custom_output_name
    assert fn("report.pdf", None) == "report.pdf"
    assert fn("report.pdf", "   ") == "report.pdf"
    assert fn("report.pdf", "My Final Report") == "My_Final_Report.pdf"
    assert fn("report.pdf", "custom.pdf") == "custom.pdf"
    assert fn("report.pdf", "../../etc/passwd") == "passwd.pdf"
    assert fn("report.pdf", "evil\r\nname.exe") == "evil_name_exe.pdf"
    assert fn("converted_pdfs.zip", "Q4 Pack") == "Q4_Pack.zip"


def test_validate_ocr_lang_allowlist():
    assert validate_ocr_lang(None) == "eng"
    assert validate_ocr_lang("  ") == "eng"
    assert validate_ocr_lang("HIN") == "hin"
    assert validate_ocr_lang("eng+hin") == "eng+hin"
    for bad in ("xx", "eng;rm", "../../etc", "klingon"):
        with pytest.raises(ValidationError) as exc_info:
            validate_ocr_lang(bad)
        assert exc_info.value.code == "VALIDATION_ERROR"


def test_formats_exposes_ocr_languages_and_feature_flags(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["features"]["ocr_lang"] is True
    assert body["features"]["output_name"] is True
    ids = [item["id"] for item in body["ocr_languages"]]
    assert "eng" in ids and "hin" in ids and "eng+hin" in ids


def test_convert_applies_custom_output_name_and_ocr_lang(client, monkeypatch):
    seen_langs: list[str] = []

    def fake_ocr(_img, lang="eng"):
        seen_langs.append(lang)
        return "Recognized text"

    monkeypatch.setattr(text_module.pytesseract, "image_to_string", fake_ocr)

    r_ok = client.post(
        "/convert",
        data={
            "file": (BytesIO(_make_png()), "scan.png"),
            "target_format": "txt",
            "ocr_lang": "hin",
            "output_name": "Hindi Scan",
        },
        content_type="multipart/form-data",
    )
    assert r_ok.status_code == 200
    assert seen_langs == ["hin"]
    assert 'filename="Hindi_Scan.txt"' in r_ok.headers["Content-Disposition"]
    assert r_ok.get_data(as_text=True) == "Recognized text"

    r_bad = client.post(
        "/convert",
        data={
            "file": (BytesIO(b"hello"), "a.txt"),
            "target_format": "txt",
            "ocr_lang": "invalid_lang",
        },
        content_type="multipart/form-data",
    )
    assert r_bad.status_code == 400
    assert r_bad.get_json()["error"]["code"] == "VALIDATION_ERROR"
    assert options_module.get_ocr_lang() == "eng"


def test_batch_and_merge_apply_custom_output_name(client):
    r_batch = client.post(
        "/convert-batch",
        data={
            "files": [(BytesIO(b"hi"), "a.txt")],
            "target_format": "pdf",
            "output_name": "My Batch",
        },
        content_type="multipart/form-data",
    )
    assert r_batch.status_code == 200
    assert 'filename="My_Batch.zip"' in r_batch.headers["Content-Disposition"]

    r_merge = client.post(
        "/merge",
        data={
            "files": [(BytesIO(b"one"), "a.txt"), (BytesIO(b"two"), "b.txt")],
            "target_format": "pdf",
            "output_name": "Combined Doc",
        },
        content_type="multipart/form-data",
    )
    assert r_merge.status_code == 200
    assert 'filename="Combined_Doc.pdf"' in r_merge.headers["Content-Disposition"]
