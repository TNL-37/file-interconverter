"""Image conversion, orientation normalization, fidelity, and streaming packing."""

from __future__ import annotations

from collections.abc import Iterable
from io import BytesIO
import tempfile
from typing import Any
import zipfile

from PIL import Image, ImageOps

from converters.office import check_deadline
from converters.options import effective_jpeg_quality, get_image_max_dim
from utilities.filenames import unique_filename
from validators import ValidationError

MIME_PNG = "image/png"
MIME_JPEG = "image/jpeg"
MIME_PDF = "application/pdf"
WHITE_RGB = (255, 255, 255)
_SPOOL_MAX_BYTES = 8 * 1024 * 1024


def _safe_close(obj: Any) -> None:
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _valid_dpi(raw_dpi: Any) -> tuple[float, float] | None:
    if not isinstance(raw_dpi, tuple) or len(raw_dpi) != 2:
        return None
    try:
        x_dpi, y_dpi = float(raw_dpi[0]), float(raw_dpi[1])
    except (TypeError, ValueError):
        return None
    if 1.0 <= x_dpi <= 2400.0 and 1.0 <= y_dpi <= 2400.0:
        return (round(x_dpi, 2), round(y_dpi, 2))
    return None


def _extract_image_metadata(img: Image.Image) -> dict[str, Any]:
    """Capture safe fidelity metadata (ICC profile, DPI) from a PIL Image."""
    meta: dict[str, Any] = {}
    icc = img.info.get("icc_profile")
    if isinstance(icc, (bytes, bytearray)) and len(icc) > 0:
        meta["icc_profile"] = bytes(icc)
    dpi = _valid_dpi(img.info.get("dpi"))
    if dpi is not None:
        meta["dpi"] = dpi
    return meta


def _apply_image_metadata(target: Image.Image, meta: dict[str, Any]) -> None:
    if "icc_profile" in meta:
        target.info["icc_profile"] = meta["icc_profile"]
    if "dpi" in meta:
        target.info["dpi"] = meta["dpi"]


def _maybe_resize_image(img: Image.Image) -> tuple[Image.Image, bool]:
    """Proportionally downscale an image when a request-scoped max_dim is active.

    Returns ``(image, created_copy)``.
    """
    max_dim = get_image_max_dim()
    if max_dim is None:
        return img, False
    w, h = img.size
    if w <= max_dim and h <= max_dim:
        return img, False
    meta = _extract_image_metadata(img)
    resized = img.copy()
    resized.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    _apply_image_metadata(resized, meta)
    return resized, True


def _save_image(img: Image.Image, buf: BytesIO, fmt: str) -> None:
    """Encode an image using request-scoped resize, JPEG quality, ICC, and DPI."""
    meta = _extract_image_metadata(img)
    target_img, created_copy = _maybe_resize_image(img)
    save_kwargs: dict[str, Any] = {}
    if fmt in ("JPEG", "PNG", "TIFF", "WEBP", "AVIF"):
        if "icc_profile" in meta:
            save_kwargs["icc_profile"] = meta["icc_profile"]
        if "dpi" in meta and fmt in ("JPEG", "PNG", "TIFF"):
            save_kwargs["dpi"] = meta["dpi"]
    elif fmt == "PDF" and "dpi" in meta:
        save_kwargs["resolution"] = float(meta["dpi"][0])

    try:
        if fmt == "JPEG":
            target_img.save(
                buf,
                format="JPEG",
                quality=effective_jpeg_quality(),
                optimize=True,
                **save_kwargs,
            )
        else:
            target_img.save(buf, format=fmt, **save_kwargs)
    finally:
        if created_copy:
            _safe_close(target_img)


def apply_exif_orientation(img: Image.Image) -> Image.Image:
    """Apply EXIF orientation metadata to pixels so output images are upright."""
    meta = _extract_image_metadata(img)
    try:
        oriented = ImageOps.exif_transpose(img)
        if oriented is not img:
            _apply_image_metadata(oriented, meta)
        return oriented
    except Exception:
        return img


def load_oriented_image(file_bytes: bytes) -> Image.Image:
    """Open image bytes, apply EXIF auto-transpose, and return a detached copy."""
    with Image.open(BytesIO(file_bytes)) as opened:
        meta = _extract_image_metadata(opened)
        oriented = apply_exif_orientation(opened)
        try:
            copy_img = oriented.copy()
            _apply_image_metadata(copy_img, meta)
            return copy_img
        finally:
            if oriented is not opened:
                _safe_close(oriented)


def flatten_to_rgb(
    img: Image.Image,
    background: tuple[int, int, int] = WHITE_RGB,
) -> Image.Image:
    """Convert any image to RGB, compositing transparency onto a solid background."""
    meta = _extract_image_metadata(img)
    if img.mode == "RGB":
        return img
    has_alpha = img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    )
    if has_alpha:
        rgba = img.convert("RGBA")
        canvas = Image.new("RGBA", rgba.size, (*background, 255))
        composited = None
        try:
            composited = Image.alpha_composite(canvas, rgba)
            result = composited.convert("RGB")
            _apply_image_metadata(result, meta)
            return result
        finally:
            _safe_close(composited)
            _safe_close(canvas)
            _safe_close(rgba)
    result = img.convert("RGB")
    _apply_image_metadata(result, meta)
    return result


def _encode_one_image(img: Image.Image, fmt: str, *, owns_image: bool) -> bytes:
    out_img = img
    created_flat = False
    try:
        if fmt == "JPEG":
            out_img = flatten_to_rgb(img)
            created_flat = out_img is not img
        buf = BytesIO()
        _save_image(out_img, buf, fmt)
        return buf.getvalue()
    finally:
        if created_flat:
            _safe_close(out_img)
        if owns_image:
            _safe_close(img)


def pack_images_iter(
    images: Iterable[Image.Image],
    base_name: str,
    target: str,
    *,
    owns_images: bool = False,
) -> tuple[bytes, str, str]:
    """Stream-encode one image or a spooled ZIP archive of page images."""
    fmt = "JPEG" if target == "jpeg" else "PNG"
    mime = MIME_JPEG if target == "jpeg" else MIME_PNG
    iterator = iter(images)

    first = next(iterator, None)
    if first is None:
        raise ValidationError("No images available to encode.", code="VALIDATION_ERROR")

    check_deadline("Image encoding timed out. Try fewer pages or fast mode.")
    second = next(iterator, None)
    if second is None:
        data = _encode_one_image(first, fmt, owns_image=owns_images)
        return data, f"{base_name}.{target}", mime

    used_names: set[str] = set()
    spool = tempfile.SpooledTemporaryFile(max_size=_SPOOL_MAX_BYTES)
    try:
        with zipfile.ZipFile(spool, "w", zipfile.ZIP_DEFLATED) as zf:
            for idx, img in ((1, first), (2, second)):
                check_deadline(
                    "Image encoding timed out. Try fewer pages or fast mode."
                )
                encoded = _encode_one_image(img, fmt, owns_image=owns_images)
                entry_name = unique_filename(
                    f"{base_name}_page_{idx}.{target}",
                    used_names,
                    fallback=f"page_{idx}.{target}",
                    reserved=(),
                    allow_unicode=True,
                )
                zf.writestr(entry_name, encoded)

            idx = 3
            for img in iterator:
                check_deadline(
                    "Image encoding timed out. Try fewer pages or fast mode."
                )
                encoded = _encode_one_image(img, fmt, owns_image=owns_images)
                entry_name = unique_filename(
                    f"{base_name}_page_{idx}.{target}",
                    used_names,
                    fallback=f"page_{idx}.{target}",
                    reserved=(),
                    allow_unicode=True,
                )
                zf.writestr(entry_name, encoded)
                idx += 1

        spool.seek(0)
        return spool.read(), f"{base_name}_{target}s.zip", "application/zip"
    finally:
        spool.close()


def pack_images(
    images: list[Image.Image], base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Return a single encoded image or a ZIP archive of page images."""
    return pack_images_iter(images, base_name, target, owns_images=False)


def convert_image_bytes(
    file_bytes: bytes, base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Convert an image input to PNG, JPEG, or a single-page PDF."""
    if target not in ("png", "jpeg", "pdf"):
        raise ValidationError(f"Unsupported image target format: {target}")
    img = load_oriented_image(file_bytes)
    prepared = img
    try:
        if target in ("jpeg", "pdf"):
            prepared = flatten_to_rgb(img)
        buf = BytesIO()
        fmt = "JPEG" if target == "jpeg" else target.upper()
        _save_image(prepared, buf, fmt)
        mime = {
            "png": MIME_PNG,
            "jpeg": MIME_JPEG,
            "pdf": MIME_PDF,
        }[target]
        return buf.getvalue(), f"{base_name}.{target}", mime
    finally:
        if prepared is not img:
            _safe_close(prepared)
        _safe_close(img)
