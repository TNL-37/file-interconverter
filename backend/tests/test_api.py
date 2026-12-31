from io import BytesIO
import json
import zipfile

from PIL import Image
from pypdf import PdfReader
import pytest

from app import app


@pytest.fixture()
def client():
    app.config["TESTING"] = True
    with app.test_client() as test_client:
        yield test_client


def _make_png_bytes(color=(255, 0, 0)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (32, 32), color=color).save(buf, format="PNG")
    return buf.getvalue()


def test_health_endpoint(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ok"}


def test_rejects_fake_pdf_magic_bytes(client):
    resp = client.post(
        "/convert",
        data={
            "file": (BytesIO(b"not a real pdf"), "fake.pdf"),
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["error"]["code"] == "CONTENT_MISMATCH"
    assert "valid PDF" in body["error"]["message"]


def test_rejects_binary_disguised_as_txt(client):
    resp = client.post(
        "/convert",
        data={
            "file": (BytesIO(b"\x00\x01\x02binary"), "bad.txt"),
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["error"]["code"] == "CONTENT_MISMATCH"
    assert "Binary file" in body["error"]["message"]


def test_convert_png_to_jpeg(client):
    resp = client.post(
        "/convert",
        data={
            "file": (BytesIO(_make_png_bytes()), "sample.png"),
            "target_format": "jpeg",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.data.startswith(b"\xff\xd8\xff")


def test_convert_txt_to_pdf_docx_pptx(client):
    payload = b"Hello world\n\nSecond paragraph for slide wrapping test."
    for target, magic in [
        ("pdf", b"%PDF-"),
        ("docx", b"PK\x03\x04"),
        ("pptx", b"PK\x03\x04"),
    ]:
        resp = client.post(
            "/convert",
            data={
                "file": (BytesIO(payload), "notes.txt"),
                "target_format": target,
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        assert resp.data.startswith(magic)


def test_convert_batch_returns_zip(client):
    resp = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(_make_png_bytes((255, 0, 0))), "a.png"),
                (BytesIO(_make_png_bytes((0, 255, 0))), "b.png"),
            ],
            "target_format": "jpeg",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    with zipfile.ZipFile(BytesIO(resp.data)) as zf:
        assert sorted(zf.namelist()) == ["a.jpeg", "b.jpeg", "manifest.json"]
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["total"] == 2
        assert manifest["succeeded"] == 2
        assert manifest["failed"] == 0


def test_convert_batch_enforces_max_files(client):
    files = [(BytesIO(b"hi"), f"f{i}.txt") for i in range(6)]
    resp = client.post(
        "/convert-batch",
        data={"files": files, "target_format": "pdf"},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "Maximum 5 files" in body["error"]["message"]


def test_merge_cross_format_into_pdf(client):
    resp = client.post(
        "/merge",
        data={
            "files": [
                (BytesIO(b"Page one from text"), "intro.txt"),
                (BytesIO(_make_png_bytes()), "diagram.png"),
            ],
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    reader = PdfReader(BytesIO(resp.data))
    assert len(reader.pages) == 2


def test_merge_requires_at_least_two_files(client):
    resp = client.post(
        "/merge",
        data={
            "files": [(BytesIO(b"only one"), "solo.txt")],
            "target_format": "pdf",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    body = resp.get_json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "at least 2 files" in body["error"]["message"]
