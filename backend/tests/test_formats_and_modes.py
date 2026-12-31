"""Unit and API tests for B1 server-driven /formats notices and conversion modes."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image
import pytest

import app as app_module
from converters import (
    DISPATCH_TABLE,
    SUPPORTED_MODES,
    convert_file,
    merge_files,
)
from converters import options as options_module
from converters import pdf as pdf_module
from converters import text as text_module
from validators import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def test_formats_payload_exposes_modes_and_merge_warnings(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    body = resp.get_json()

    mode_ids = [item["id"] for item in body["modes"]]
    assert mode_ids == list(SUPPORTED_MODES)
    for item in body["modes"]:
        assert item["label"]
        assert item["description"]

    assert set(body["merge_warnings"]) == {"txt", "docx", "pptx"}

    by_pair = {(row["source"], row["target"]): row for row in body["matrix"]}
    assert len(by_pair) == len(DISPATCH_TABLE)
    assert by_pair[("pdf", "txt")]["modes"] == ["standard", "ocr"]
    assert by_pair[("pdf", "pptx")]["modes"] == ["standard", "fast", "high_quality"]
    assert by_pair[("txt", "pdf")]["modes"] == ["standard"]


def test_validate_conversion_mode_and_scale_adjustments():
    assert options_module.validate_conversion_mode(None) == "standard"
    assert options_module.validate_conversion_mode("  OCR ") == "ocr"
    assert options_module.validate_conversion_mode("high_quality") == "high_quality"
    assert options_module.validate_conversion_mode("fast") == "fast"

    with pytest.raises(ValidationError) as exc_info:
        options_module.validate_conversion_mode("ultra")
    assert exc_info.value.code == "VALIDATION_ERROR"

    assert options_module.effective_render_scale(2.0, "standard") == 2.0
    assert options_module.effective_render_scale(2.0, "ocr") == 2.0
    assert options_module.effective_render_scale(2.0, "fast") == 1.25
    assert options_module.effective_render_scale(2.0, "high_quality") == 3.0
    assert options_module.effective_render_scale(0.6, "fast") == 0.75
    assert options_module.effective_render_scale(3.0, "high_quality") == 3.5


def test_pdf_to_txt_ocr_mode_bypasses_embedded_text(monkeypatch):
    pdf_bytes, _, _ = convert_file(b"Embedded PDF line", "txt", "pdf", "doc")

    calls: list[str] = []

    def fake_render(_data, scale=None):
        calls.append(f"render:{scale}")
        return [Image.new("RGB", (20, 20), (255, 255, 255))]

    def fake_ocr(_img, lang="eng"):
        calls.append("ocr")
        return "OCR OVERRIDE TEXT"

    monkeypatch.setattr(text_module, "render_pdf_pages", fake_render)
    monkeypatch.setattr(text_module.pytesseract, "image_to_string", fake_ocr)

    normal_bytes, _, _ = convert_file(pdf_bytes, "pdf", "txt", "doc", mode="standard")
    assert b"Embedded PDF line" in normal_bytes
    assert calls == []

    ocr_bytes, _, _ = convert_file(pdf_bytes, "pdf", "txt", "doc", mode="ocr")
    assert ocr_bytes.decode("utf-8") == "OCR OVERRIDE TEXT"
    assert calls == ["render:2.0", "ocr"]


def test_raster_routes_pass_mode_scaled_dpi(monkeypatch):
    pdf_bytes, _, _ = convert_file(b"Scale check", "txt", "pdf", "doc")
    seen_scales: list[float] = []

    class FakeRendered:
        def to_pil(self):
            return Image.new("RGB", (32, 32), (240, 240, 240))

    class FakePage:
        def render(self, scale=1.0):
            seen_scales.append(scale)
            return FakeRendered()

    class FakeDoc:
        def __init__(self, _bytes):
            self._pages = [FakePage()]

        def __len__(self):
            return len(self._pages)

        def __getitem__(self, idx):
            return self._pages[idx]

        def close(self):
            pass

    monkeypatch.setattr(pdf_module.pdfium, "PdfDocument", FakeDoc)

    convert_file(pdf_bytes, "pdf", "png", "doc", mode="fast")
    convert_file(pdf_bytes, "pdf", "pptx", "doc", mode="high_quality")
    merge_files(
        [(pdf_bytes, "pdf", "a.pdf"), (pdf_bytes, "pdf", "b.pdf")],
        "png",
        mode="fast",
    )
    assert seen_scales == [1.25, 3.0, 1.25, 1.25]


def test_api_rejects_invalid_mode_on_all_conversion_endpoints(client):
    for endpoint, payload in [
        (
            "/convert",
            {
                "file": (BytesIO(b"hello"), "a.txt"),
                "target_format": "pdf",
                "mode": "bogus",
            },
        ),
        (
            "/convert-batch",
            {
                "files": [(BytesIO(b"hello"), "a.txt")],
                "target_format": "pdf",
                "mode": "bogus",
            },
        ),
        (
            "/merge",
            {
                "files": [
                    (BytesIO(b"one"), "a.txt"),
                    (BytesIO(b"two"), "b.txt"),
                ],
                "target_format": "pdf",
                "mode": "bogus",
            },
        ),
    ]:
        resp = client.post(endpoint, data=payload, content_type="multipart/form-data")
        assert resp.status_code == 400
        assert resp.get_json()["error"]["code"] == "VALIDATION_ERROR"


def test_frontend_app_js_has_no_hardcoded_fidelity_warnings():
    app_js = (REPO_ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
    assert "renders each page as an image slide" not in app_js
    assert "DOCX ↔ PPTX transfers extracted text only" not in app_js
    assert "uses English OCR (Tesseract)" not in app_js
    assert "Cross-format merge into TXT/DOCX/PPTX combines" not in app_js
    assert "conversionModeSelect" in app_js
    assert 'formData.append("mode"' in app_js
