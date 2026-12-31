"""Unit and API tests for B4 JPEG quality control and mode-derived presets."""

from __future__ import annotations

from io import BytesIO
import random
import zipfile

from PIL import Image
import pytest

import app as app_module
from converters import image as image_module
from converters import options as options_module
from converters import validate_image_quality
from validators import ValidationError


def _make_noisy_image(
    size: tuple[int, int] = (128, 128), seed: int = 42
) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", size)
    pixels = [
        (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
        for _ in range(size[0] * size[1])
    ]
    img.putdata(pixels)
    return img


def _make_noisy_png(size: tuple[int, int] = (128, 128)) -> bytes:
    buf = BytesIO()
    _make_noisy_image(size).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def test_validate_image_quality_and_mode_presets():
    assert validate_image_quality(None) is None
    assert validate_image_quality("   ") is None
    assert validate_image_quality("10") == 10
    assert validate_image_quality(" 85 ") == 85
    assert validate_image_quality("100") == 100

    for bad in ("0", "9", "101", "-5", "85.5", "high", "1e2"):
        with pytest.raises(ValidationError) as exc_info:
            validate_image_quality(bad)
        assert exc_info.value.code == "VALIDATION_ERROR"

    assert options_module.effective_jpeg_quality("fast") == 65
    assert options_module.effective_jpeg_quality("standard") == 85
    assert options_module.effective_jpeg_quality("ocr") == 85
    assert options_module.effective_jpeg_quality("high_quality") == 95
    assert options_module.effective_jpeg_quality("fast", explicit_quality=40) == 40


def test_pack_images_applies_jpeg_quality_single_and_zip():
    img1 = _make_noisy_image(seed=1)
    img2 = _make_noisy_image(seed=2)

    with options_module.image_quality(20):
        single_low, _, _ = image_module.pack_images([img1], "p", "jpeg")
        zip_low, _, _ = image_module.pack_images([img1, img2], "p", "jpeg")
    with options_module.image_quality(95):
        single_high, _, _ = image_module.pack_images([img1], "p", "jpeg")
        zip_high, _, _ = image_module.pack_images([img1, img2], "p", "jpeg")

    assert len(single_low) < len(single_high)
    with (
        zipfile.ZipFile(BytesIO(zip_low)) as zf_lo,
        zipfile.ZipFile(BytesIO(zip_high)) as zf_hi,
    ):
        assert len(zf_lo.read("p_page_1.jpeg")) < len(zf_hi.read("p_page_1.jpeg"))


def test_formats_exposes_image_quality_bounds_and_modes(client):
    resp = client.get("/formats")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["image_quality"] == {"min": 10, "max": 100, "default": 85}
    assert body["features"]["jpeg_quality"] is True
    by_pair = {(r["source"], r["target"]): r for r in body["matrix"]}
    assert by_pair[("png", "jpeg")]["modes"] == ["standard", "fast", "high_quality"]
    assert by_pair[("jpeg", "jpeg")]["modes"] == ["standard", "fast", "high_quality"]


def test_convert_png_to_jpeg_respects_quality_and_mode(client):
    raw_png = _make_noisy_png()

    low = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw_png), "noise.png"),
            "target_format": "jpeg",
            "quality": "20",
        },
        content_type="multipart/form-data",
    )
    high = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw_png), "noise.png"),
            "target_format": "jpeg",
            "quality": "95",
        },
        content_type="multipart/form-data",
    )
    assert low.status_code == 200 and low.data.startswith(b"\xff\xd8\xff")
    assert high.status_code == 200 and high.data.startswith(b"\xff\xd8\xff")
    assert len(low.data) < len(high.data)

    fast = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw_png), "noise.png"),
            "target_format": "jpeg",
            "mode": "fast",
        },
        content_type="multipart/form-data",
    )
    hq = client.post(
        "/convert",
        data={
            "file": (BytesIO(raw_png), "noise.png"),
            "target_format": "jpeg",
            "mode": "high_quality",
        },
        content_type="multipart/form-data",
    )
    assert fast.status_code == 200 and hq.status_code == 200
    assert len(fast.data) < len(hq.data)


def test_api_rejects_invalid_quality_on_all_conversion_endpoints(client):
    for endpoint, payload in [
        (
            "/convert",
            {
                "file": (BytesIO(b"hello"), "a.txt"),
                "target_format": "jpeg",
                "quality": "5",
            },
        ),
        (
            "/convert-batch",
            {
                "files": [(BytesIO(b"hello"), "a.txt")],
                "target_format": "jpeg",
                "quality": "105",
            },
        ),
        (
            "/merge",
            {
                "files": [(BytesIO(b"one"), "a.txt"), (BytesIO(b"two"), "b.txt")],
                "target_format": "jpeg",
                "quality": "bad",
            },
        ),
    ]:
        resp = client.post(endpoint, data=payload, content_type="multipart/form-data")
        assert resp.status_code == 400
        assert resp.get_json()["error"]["code"] == "VALIDATION_ERROR"
