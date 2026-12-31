"""Image conversion, orientation normalization, and multi-page packing helpers."""

from __future__ import annotations

from io import BytesIO
import zipfile

from PIL import Image, ImageOps

from converters.options import effective_jpeg_quality, get_image_max_dim
from validators import ValidationError

MIME_PNG = "image/png"
MIME_JPEG = "image/jpeg"
MIME_PDF = "application/pdf"
WHITE_RGB = (255, 255, 255)


def _maybe_resize_image(img: Image.Image) -> Image.Image:
    """Proportionally downscale an image when a request-scoped max_dim is active."""
    max_dim = get_image_max_dim()
    if max_dim is None:
        return img
    w, h = img.size
    if w <= max_dim and h <= max_dim:
        return img
    resized = img.copy()
    resized.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    return resized


def _save_image(img: Image.Image, buf: BytesIO, fmt: str) -> None:
    """Encode an image using request-scoped resize and JPEG quality options."""
    target_img = _maybe_resize_image(img)
    if fmt == "JPEG":
        target_img.save(
            buf, format="JPEG", quality=effective_jpeg_quality(), optimize=True
        )
    else:
        target_img.save(buf, format=fmt)


def apply_exif_orientation(img: Image.Image) -> Image.Image:
    """Apply EXIF orientation metadata to pixels so output images are upright."""
    try:
        return ImageOps.exif_transpose(img)
    except Exception:
        return img


def load_oriented_image(file_bytes: bytes) -> Image.Image:
    """Open image bytes, apply EXIF auto-transpose, and return a detached copy."""
    with Image.open(BytesIO(file_bytes)) as opened:
        oriented = apply_exif_orientation(opened)
        return oriented.copy()


def flatten_to_rgb(
    img: Image.Image,
    background: tuple[int, int, int] = WHITE_RGB,
) -> Image.Image:
    """Convert any image to RGB, compositing transparency onto a solid background."""
    if img.mode == "RGB":
        return img
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    )
    if has_alpha:
        rgba = img.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (*background, 255))
        return Image.alpha_composite(canvas, rgba).convert("RGB")
    return img.convert("RGB")


def pack_images(
    images: list[Image.Image], base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Return a single encoded image or a ZIP archive of page images."""
    fmt = "JPEG" if target == "jpeg" else "PNG"
    mime = MIME_JPEG if target == "jpeg" else MIME_PNG

    if len(images) == 1:
        img = flatten_to_rgb(images[0]) if fmt == "JPEG" else images[0]
        buf = BytesIO()
        _save_image(img, buf, fmt)
        return buf.getvalue(), f"{base_name}.{target}", mime

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, img in enumerate(images, 1):
            out_img = flatten_to_rgb(img) if fmt == "JPEG" else img
            img_buf = BytesIO()
            _save_image(out_img, img_buf, fmt)
            zf.writestr(f"{base_name}_page_{idx}.{target}", img_buf.getvalue())
    return zip_buf.getvalue(), f"{base_name}_{target}s.zip", "application/zip"


def convert_image_bytes(
    file_bytes: bytes, base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Convert an image input to PNG, JPEG, or a single-page PDF."""
    if target not in ("png", "jpeg", "pdf"):
        raise ValidationError(f"Unsupported image target format: {target}")
    img = load_oriented_image(file_bytes)
    if target in ("jpeg", "pdf"):
        img = flatten_to_rgb(img)
    buf = BytesIO()
    fmt = "JPEG" if target == "jpeg" else target.upper()
    _save_image(img, buf, fmt)
    mime = {
        "png": MIME_PNG,
        "jpeg": MIME_JPEG,
        "pdf": MIME_PDF,
    }[target]
    return buf.getvalue(), f"{base_name}.{target}", mime
