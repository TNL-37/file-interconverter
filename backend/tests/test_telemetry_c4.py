"""Tests for C4 telemetry parity (max_dim, strip_metadata, rotate) and PDF resize."""

from __future__ import annotations

from io import BytesIO
import json
import logging

from PIL import Image
from pypdf import PdfReader, PdfWriter
import pytest

import app as app_module
import observability

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def _make_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=300)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _make_png(width: int = 600, height: int = 300) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (width, height), (20, 100, 180)).save(buf, format="PNG")
    return buf.getvalue()


def _last_request_event(caplog: pytest.LogCaptureFixture) -> dict:
    fmt = observability.JsonLogFormatter()
    for record in reversed(caplog.records):
        if record.getMessage() == "request_completed":
            return json.loads(fmt.format(record))
    raise AssertionError("No request_completed log record captured")


def test_convert_batch_merge_emit_c4_log_fields(client, caplog):
    caplog.set_level(logging.INFO, logger=observability.APP_LOGGER_NAME)
    pdf_bytes = _make_pdf()

    caplog.clear()
    r1 = client.post(
        "/convert",
        data={
            "file": (BytesIO(pdf_bytes), "doc.pdf"),
            "target_format": "pdf",
            "rotate": "90",
            "strip_metadata": "true",
        },
        content_type="multipart/form-data",
    )
    assert r1.status_code == 200
    ev1 = _last_request_event(caplog)
    assert ev1["rotate"] == 90
    assert ev1["strip_metadata"] is True
    assert ev1["max_dim"] is None
    assert ev1["mode"] == "standard"
    assert "quality" in ev1
    assert ev1["ocr_lang"] == "eng"

    caplog.clear()
    r2 = client.post(
        "/convert-batch",
        data={
            "files": [(BytesIO(pdf_bytes), "a.pdf")],
            "target_format": "pdf",
            "rotate": "180",
            "strip_metadata": "true",
        },
        content_type="multipart/form-data",
    )
    assert r2.status_code == 200
    ev2 = _last_request_event(caplog)
    assert ev2["rotate"] == 180
    assert ev2["strip_metadata"] is True

    caplog.clear()
    r3 = client.post(
        "/merge",
        data={
            "files": [(BytesIO(pdf_bytes), "a.pdf"), (BytesIO(pdf_bytes), "b.pdf")],
            "target_format": "pdf",
            "rotate": "270",
            "strip_metadata": "true",
        },
        content_type="multipart/form-data",
    )
    assert r3.status_code == 200
    ev3 = _last_request_event(caplog)
    assert ev3["rotate"] == 270
    assert ev3["strip_metadata"] is True


def test_image_to_pdf_honors_max_dim_and_logs_it(client, caplog):
    caplog.set_level(logging.INFO, logger=observability.APP_LOGGER_NAME)
    png_bytes = _make_png(600, 300)

    r_full = client.post(
        "/convert",
        data={"file": (BytesIO(png_bytes), "wide.png"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    assert r_full.status_code == 200
    full_width = float(PdfReader(BytesIO(r_full.data)).pages[0].mediabox.width)

    caplog.clear()
    r_small = client.post(
        "/convert",
        data={
            "file": (BytesIO(png_bytes), "wide.png"),
            "target_format": "pdf",
            "max_dim": "200",
        },
        content_type="multipart/form-data",
    )
    assert r_small.status_code == 200
    small_width = float(PdfReader(BytesIO(r_small.data)).pages[0].mediabox.width)
    assert small_width < full_width

    ev = _last_request_event(caplog)
    assert ev["max_dim"] == 200
    assert ev["strip_metadata"] is False
    assert ev["rotate"] is None
