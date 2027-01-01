"""Image conversion, modern codecs, multi-page TIFF, fidelity, and streaming."""

from __future__ import annotations

from collections.abc import Iterable
from io import BytesIO
import tempfile
from typing import Any
import zipfile

from PIL import Image, ImageOps, ImageSequence

from config import settings
from converters.office import check_deadline
from converters.options import effective_jpeg_quality, get_image_max_dim
from utilities.filenames import unique_filename
from validators import ValidationError

MIME_PNG = "image/png"
MIME_JPEG = "image/jpeg"
MIME_WEBP = "image/webp"
MIME_AVIF = "image/avif"
MIME_BMP = "image/bmp"
MIME_TIFF = "image/tiff"
MIME_HEIC = "image/heic"
MIME_HEIF = "image/heif"
MIME_PDF = "application/pdf"
WHITE_RGB = (255, 255, 255)
_SPOOL_MAX_BYTES = 8 * 1024 * 1024

_HEIF_REGISTERED = False


def ensure_heif_registered() -> bool:
    """Register pillow-heif opener lazily when installed; return availability."""
    global _HEIF_REGISTERED
    if _HEIF_REGISTERED:
        return True
    try:
        import pillow_heif

        pillow_heif.register_heif_opener()
        _HEIF_REGISTERED = True
        return True
    except Exception:
        return False


def is_heif_available() -> bool:
    """Return True when HEIC/HEIF decoding and encoding are genuinely available."""
    return ensure_heif_registered()


IMAGE_MIME_TYPES: dict[str, str] = {
    "png": MIME_PNG,
    "jpeg": MIME_JPEG,
    "webp": MIME_WEBP,
    "avif": MIME_AVIF,
    "bmp": MIME_BMP,
    "tiff": MIME_TIFF,
    "heic": MIME_HEIC,
    "heif": MIME_HEIF,
}

IMAGE_PILLOW_FORMATS: dict[str, str] = {
    "png": "PNG",
    "jpeg": "JPEG",
    "webp": "WEBP",
    "avif": "AVIF",
    "bmp": "BMP",
    "tiff": "TIFF",
    "heic": "HEIF",
    "heif": "HEIF",
    "pdf": "PDF",
}

ALPHA_CAPABLE_TARGETS: frozenset[str] = frozenset(
    {"png", "webp", "avif", "tiff", "heic", "heif"}
)
LOSSY_QUALITY_FORMATS: frozenset[str] = frozenset({"JPEG", "WEBP", "AVIF", "HEIF"})
RASTER_IMAGE_FORMATS: frozenset[str] = frozenset(IMAGE_MIME_TYPES)


def get_available_image_formats() -> tuple[str, ...]:
    """Return image formats supported in the current runtime environment."""
    base = ["png", "jpeg", "webp", "avif", "bmp", "tiff"]
    if is_heif_available():
        base.extend(["heic", "heif"])
    return tuple(base)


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


def _normalize_unusual_mode(img: Image.Image) -> tuple[Image.Image, bool]:
    """Normalize high-bit integer/float TIFF modes safely without ImageMath."""
    if img.mode in ("I", "I;16", "I;16B", "I;16L", "I;16N", "F"):
        meta = _extract_image_metadata(img)
        converted = img.convert("RGB")
        _apply_image_metadata(converted, meta)
        return converted, True
    return img, False


def _maybe_resize_image(img: Image.Image) -> tuple[Image.Image, bool]:
    """Proportionally downscale an image when a request-scoped max_dim is active."""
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


def _prepare_for_format(img: Image.Image, fmt: str) -> tuple[Image.Image, bool]:
    """Normalize pixel mode for the target codec while preserving valid alpha."""
    if fmt in ("JPEG", "BMP", "PDF"):
        flat = flatten_to_rgb(img)
        return flat, flat is not img
    norm, created = _normalize_unusual_mode(img)
    if fmt == "WEBP" and norm.mode not in ("RGB", "RGBA"):
        meta = _extract_image_metadata(norm)
        target = norm.convert("RGBA" if "transparency" in norm.info else "RGB")
        _apply_image_metadata(target, meta)
        if created:
            _safe_close(norm)
        return target, True
    if fmt in ("AVIF", "HEIF") and norm.mode not in ("RGB", "RGBA"):
        meta = _extract_image_metadata(norm)
        has_alpha = norm.mode in ("LA", "PA") or (
            norm.mode == "P" and "transparency" in norm.info
        )
        target = norm.convert("RGBA" if has_alpha else "RGB")
        _apply_image_metadata(target, meta)
        if created:
            _safe_close(norm)
        return target, True
    return norm, created


def _save_image(img: Image.Image, buf: BytesIO, fmt: str) -> None:
    """Encode an image using request-scoped resize, quality, ICC, and DPI options."""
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

    if fmt in LOSSY_QUALITY_FORMATS:
        save_kwargs["quality"] = effective_jpeg_quality()
        if fmt == "JPEG":
            save_kwargs["optimize"] = True
    elif fmt == "TIFF":
        save_kwargs["compression"] = "tiff_lzw"

    try:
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
    ensure_heif_registered()
    with Image.open(BytesIO(file_bytes)) as opened:
        meta = _extract_image_metadata(opened)
        oriented = apply_exif_orientation(opened)
        norm = oriented
        created_norm = False
        try:
            norm, created_norm = _normalize_unusual_mode(oriented)
            copy_img = norm.copy()
            _apply_image_metadata(copy_img, meta)
            return copy_img
        finally:
            if created_norm:
                _safe_close(norm)
            if oriented is not opened:
                _safe_close(oriented)


def load_oriented_frames(
    file_bytes: bytes,
    *,
    max_frames: int | None = None,
) -> list[Image.Image]:
    """Decode one or more frames (e.g. multi-page TIFF) enforcing frame caps."""
    ensure_heif_registered()
    limit = max_frames if max_frames is not None else settings.max_image_frames
    frames: list[Image.Image] = []
    with Image.open(BytesIO(file_bytes)) as opened:
        meta = _extract_image_metadata(opened)
        n_frames = getattr(opened, "n_frames", 1)
        if n_frames > limit:
            raise ValidationError(
                f"Image exceeds the {limit}-frame limit.",
                code="TOO_MANY_PAGES",
            )
        for idx, frame in enumerate(ImageSequence.Iterator(opened), 1):
            if idx > limit:
                for f in frames:
                    _safe_close(f)
                raise ValidationError(
                    f"Image exceeds the {limit}-frame limit.",
                    code="TOO_MANY_PAGES",
                )
            check_deadline("Image decoding timed out.")
            frame_meta = _extract_image_metadata(frame) or meta
            copied = frame.copy()
            _apply_image_metadata(copied, frame_meta)
            oriented = apply_exif_orientation(copied)
            norm, created_norm = _normalize_unusual_mode(oriented)
            final_frame = (
                norm.copy() if created_norm or oriented is not copied else copied
            )
            _apply_image_metadata(final_frame, frame_meta)
            if final_frame is not copied:
                _safe_close(copied)
            if created_norm:
                _safe_close(norm)
            if oriented is not copied and oriented is not norm:
                _safe_close(oriented)
            frames.append(final_frame)
    return frames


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
    out_img, created_prep = _prepare_for_format(img, fmt)
    try:
        buf = BytesIO()
        _save_image(out_img, buf, fmt)
        return buf.getvalue()
    finally:
        if created_prep:
            _safe_close(out_img)
        if owns_image:
            _safe_close(img)


def _save_multipage_tiff(images: list[Image.Image], *, owns_images: bool) -> bytes:
    prepared: list[Image.Image] = []
    created_flags: list[bool] = []
    try:
        for img in images:
            check_deadline("TIFF encoding timed out. Try fewer pages or fast mode.")
            resized, created_r = _maybe_resize_image(img)
            norm, created_n = _prepare_for_format(resized, "TIFF")
            if created_r and norm is not resized:
                _safe_close(resized)
            prepared.append(norm)
            created_flags.append(created_r or created_n)
        buf = BytesIO()
        first, rest = prepared[0], prepared[1:]
        meta = _extract_image_metadata(first)
        kwargs: dict[str, Any] = {"format": "TIFF", "compression": "tiff_lzw"}
        if "icc_profile" in meta:
            kwargs["icc_profile"] = meta["icc_profile"]
        if "dpi" in meta:
            kwargs["dpi"] = meta["dpi"]
        if rest:
            kwargs["save_all"] = True
            kwargs["append_images"] = rest
        first.save(buf, **kwargs)
        return buf.getvalue()
    finally:
        for p, created in zip(prepared, created_flags):
            if created:
                _safe_close(p)
        if owns_images:
            for img in images:
                _safe_close(img)


def pack_images_iter(
    images: Iterable[Image.Image],
    base_name: str,
    target: str,
    *,
    owns_images: bool = False,
) -> tuple[bytes, str, str]:
    """Stream-encode one image, a multi-page TIFF, or a spooled ZIP archive."""
    if target not in IMAGE_PILLOW_FORMATS or target == "pdf":
        raise ValidationError(f"Unsupported image target format: {target}")
    if target in ("heic", "heif") and not is_heif_available():
        raise ValidationError(
            "HEIC/HEIF codec is not available on this server.",
            code="UNSUPPORTED_FORMAT",
        )
    fmt = IMAGE_PILLOW_FORMATS[target]
    mime = IMAGE_MIME_TYPES[target]

    if target == "tiff":
        collected = list(images)
        if not collected:
            raise ValidationError(
                "No images available to encode.", code="VALIDATION_ERROR"
            )
        return (
            _save_multipage_tiff(collected, owns_images=owns_images),
            f"{base_name}.tiff",
            mime,
        )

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
    """Return a single encoded image, multi-page TIFF, or ZIP archive of images."""
    return pack_images_iter(images, base_name, target, owns_images=False)


def images_to_pdf_bytes(images: list[Image.Image]) -> bytes:
    """Save one or more PIL images as a multi-page PDF with DPI preservation."""
    if not images:
        raise ValidationError("No images available for PDF output.")
    prepared: list[Image.Image] = []
    created_flags: list[bool] = []
    try:
        dpi_val: float | None = None
        for idx, img in enumerate(images):
            resized, created_r = _maybe_resize_image(img)
            if idx == 0:
                meta = _extract_image_metadata(img)
                if "dpi" in meta:
                    dpi_val = float(meta["dpi"][0])
            flat = flatten_to_rgb(resized)
            created_f = flat is not resized
            if created_r and created_f:
                _safe_close(resized)
            prepared.append(flat)
            created_flags.append(created_r or created_f)
        buf = BytesIO()
        save_kwargs: dict[str, Any] = {"format": "PDF"}
        if dpi_val is not None:
            save_kwargs["resolution"] = dpi_val
        if len(prepared) > 1:
            save_kwargs["save_all"] = True
            save_kwargs["append_images"] = prepared[1:]
        prepared[0].save(buf, **save_kwargs)
        return buf.getvalue()
    finally:
        for p, created in zip(prepared, created_flags):
            if created:
                _safe_close(p)


def convert_image_bytes(
    file_bytes: bytes, base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Convert any supported image (including multi-page TIFF) to image or PDF."""
    if target not in IMAGE_PILLOW_FORMATS:
        raise ValidationError(f"Unsupported image target format: {target}")
    if target in ("heic", "heif") and not is_heif_available():
        raise ValidationError(
            "HEIC/HEIF codec is not available on this server.",
            code="UNSUPPORTED_FORMAT",
        )
    frames = load_oriented_frames(file_bytes)
    if target == "pdf":
        try:
            return images_to_pdf_bytes(frames), f"{base_name}.pdf", MIME_PDF
        finally:
            for f in frames:
                _safe_close(f)
    return pack_images_iter(frames, base_name, target, owns_images=True)
