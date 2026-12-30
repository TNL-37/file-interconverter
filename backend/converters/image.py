"""Image conversion and multi-page image packing helpers."""

from __future__ import annotations

from io import BytesIO
import zipfile

from PIL import Image

from validators import ValidationError

MIME_PNG = "image/png"
MIME_JPEG = "image/jpeg"
MIME_PDF = "application/pdf"


def pack_images(
    images: list[Image.Image], base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Return a single encoded image or a ZIP archive of page images."""
    fmt = "JPEG" if target == "jpeg" else "PNG"
    mime = MIME_JPEG if target == "jpeg" else MIME_PNG

    if len(images) == 1:
        img = images[0].convert("RGB") if fmt == "JPEG" else images[0]
        buf = BytesIO()
        img.save(buf, format=fmt)
        return buf.getvalue(), f"{base_name}.{target}", mime

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, img in enumerate(images, 1):
            out_img = img.convert("RGB") if fmt == "JPEG" else img
            img_buf = BytesIO()
            out_img.save(img_buf, format=fmt)
            zf.writestr(f"{base_name}_page_{idx}.{target}", img_buf.getvalue())
    return zip_buf.getvalue(), f"{base_name}_{target}s.zip", "application/zip"


def convert_image_bytes(
    file_bytes: bytes, base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Convert an image input to PNG, JPEG, or a single-page PDF."""
    if target not in ("png", "jpeg", "pdf"):
        raise ValidationError(f"Unsupported image target format: {target}")
    with Image.open(BytesIO(file_bytes)) as img:
        if target in ("jpeg", "pdf") and img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        buf = BytesIO()
        fmt = "JPEG" if target == "jpeg" else target.upper()
        img.save(buf, format=fmt)
    mime = {
        "png": MIME_PNG,
        "jpeg": MIME_JPEG,
        "pdf": MIME_PDF,
    }[target]
    return buf.getvalue(), f"{base_name}.{target}", mime
