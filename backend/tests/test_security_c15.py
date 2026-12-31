"""Security tests for C15: XMP metadata stripping and X-Request-ID on error paths."""

from __future__ import annotations

from io import BytesIO
import re

from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject
import pytest

import app as app_module
from converters import ConversionTimeoutError, ServiceBusyError
from converters.pdf import strip_pdf_metadata

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client
    app_module.limiter.reset()


def _make_pdf_with_info_and_xmp() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_metadata(
        {
            "/Author": "INFO_SECRET_AUTHOR",
            "/Title": "INFO_SECRET_TITLE",
            "/Creator": "INFO_SECRET_CREATOR",
        }
    )
    xmp_bytes = (
        b'<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description xmlns:dc="http://purl.org/dc/elements/1.1/">'
        b"<dc:creator>XMP_SECRET_AUTHOR</dc:creator>"
        b'</rdf:Description></rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    )
    xmp_stream = DecodedStreamObject()
    xmp_stream.set_data(xmp_bytes)
    xmp_stream[NameObject("/Type")] = NameObject("/Metadata")
    xmp_stream[NameObject("/Subtype")] = NameObject("/XML")
    writer._root_object[NameObject("/Metadata")] = writer._add_object(xmp_stream)

    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def test_strip_pdf_metadata_removes_info_and_xmp_streams():
    raw = _make_pdf_with_info_and_xmp()
    raw_reader = PdfReader(BytesIO(raw))
    assert raw_reader.metadata is not None
    assert raw_reader.metadata.get("/Author") == "INFO_SECRET_AUTHOR"
    assert raw_reader.metadata.get("/Title") == "INFO_SECRET_TITLE"
    assert raw_reader.metadata.get("/Creator") == "INFO_SECRET_CREATOR"
    assert raw_reader.xmp_metadata is not None
    # pypdf octal-escapes underscores in Info strings (\137), so check stable token
    assert b"SECRET" in raw
    assert b"XMP_SECRET_AUTHOR" in raw

    cleaned = strip_pdf_metadata(raw)
    reader = PdfReader(BytesIO(cleaned))
    assert reader.xmp_metadata is None
    cleaned_meta = reader.metadata or {}
    for key in ("/Author", "/Title", "/Creator"):
        assert key not in cleaned_meta
    for token in (b"SECRET", b"AUTHOR", b"TITLE", b"CREATOR", b"XMP_SECRET_AUTHOR"):
        assert token not in cleaned


def test_request_id_present_on_503_504_500_and_429(client, monkeypatch):
    def _raise_busy(*_a, **_kw):
        raise ServiceBusyError("busy", retry_after=7)

    monkeypatch.setattr(app_module, "convert_file", _raise_busy)
    r503 = client.post(
        "/convert",
        headers={"X-Request-ID": "sec-503-id"},
        data={"file": (BytesIO(b"hello"), "a.txt"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    assert r503.status_code == 503
    assert r503.headers.get("X-Request-ID") == "sec-503-id"
    assert r503.headers.get("Retry-After") == "7"

    def _raise_timeout(*_a, **_kw):
        raise ConversionTimeoutError("timed out")

    monkeypatch.setattr(app_module, "convert_file", _raise_timeout)
    r504 = client.post(
        "/convert",
        headers={"X-Request-ID": "sec-504-id"},
        data={"file": (BytesIO(b"hello"), "a.txt"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    assert r504.status_code == 504
    assert r504.headers.get("X-Request-ID") == "sec-504-id"

    def _raise_conv_err(*_a, **_kw):
        raise RuntimeError("sensitive internal path /tmp/secret")

    monkeypatch.setattr(app_module, "convert_file", _raise_conv_err)
    r500 = client.post(
        "/convert",
        data={"file": (BytesIO(b"hello"), "a.txt"), "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    assert r500.status_code == 500
    assert re.fullmatch(r"[0-9a-f]{32}", r500.headers.get("X-Request-ID", ""))
    assert "sensitive internal path" not in r500.get_data(as_text=True)

    # Trigger unhandled INTERNAL_ERROR via handle_unexpected_exception
    def _raise_formats_err():
        raise RuntimeError("unhandled secret")

    monkeypatch.setitem(app_module.app.config, "TESTING", False)
    monkeypatch.setattr(app_module, "get_formats_payload", _raise_formats_err)
    r_int = client.get("/formats", headers={"X-Request-ID": "sec-int-500"})
    assert r_int.status_code == 500
    assert r_int.headers.get("X-Request-ID") == "sec-int-500"
    assert r_int.get_json()["error"]["code"] == "INTERNAL_ERROR"
    assert "unhandled secret" not in r_int.get_data(as_text=True)

    # Trigger 429 RATE_LIMITED (default /convert limit is 20 per minute)
    app_module.limiter.reset()
    r429 = None
    for _ in range(25):
        resp = client.post("/convert", headers={"X-Request-ID": "sec-429-id"}, data={})
        if resp.status_code == 429:
            r429 = resp
            break
    assert r429 is not None
    assert r429.headers.get("X-Request-ID") == "sec-429-id"
    assert r429.headers.get("Retry-After")
    assert r429.get_json()["error"]["code"] == "RATE_LIMITED"
