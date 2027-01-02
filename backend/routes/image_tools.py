"""Dedicated image editing endpoint blueprint (crop, resize, rotate, flip, quality)."""

from __future__ import annotations

from flask import Blueprint, Response, request
from flask_limiter import Limiter

from config import Config
from converters import validate_image_quality
from converters.image import IMAGE_MIME_TYPES, edit_image_bytes
from extensions import get_runtime_hooks, record_error_code, set_log_ctx
from services.conversion import map_conversion_exception
from services.processing import (
    build_download_response,
    parse_and_validate_upload,
    parse_bool_flag,
)
from utilities.filenames import apply_custom_output_name
from validators import ValidationError


def _parse_optional_int(raw: str | None, field_name: str) -> int | None:
    if raw is None or not raw.strip():
        return None
    cleaned = raw.strip()
    try:
        return int(cleaned)
    except ValueError as exc:
        raise ValidationError(
            f"{field_name} must be a whole integer.",
            code="VALIDATION_ERROR",
        ) from exc


def _parse_optional_crop(form) -> tuple[int, int, int, int] | None:
    keys = ("crop_x", "crop_y", "crop_w", "crop_h")
    vals = [form.get(k) for k in keys]
    if all(v is None or not v.strip() for v in vals):
        return None
    parsed = [_parse_optional_int(v, k) for k, v in zip(keys, vals)]
    if any(p is None for p in parsed):
        raise ValidationError(
            "Provide all four crop parameters: crop_x, crop_y, crop_w, and crop_h.",
            code="VALIDATION_ERROR",
        )
    cx, cy, cw, ch = parsed
    assert cx is not None and cy is not None and cw is not None and ch is not None
    return (cx, cy, cw, ch)


def create_image_tools_blueprint(
    limiter: Limiter, active_settings: Config
) -> Blueprint:
    """Build blueprint exposing POST /image/edit for dedicated image editing."""
    bp = Blueprint("image_tools", __name__)

    @bp.route("/image/edit", methods=["POST"])
    @limiter.limit(active_settings.ratelimit_convert)
    def image_edit() -> Response | tuple[Response, int]:
        if "file" not in request.files:
            record_error_code("VALIDATION_ERROR")
            return map_conversion_exception(
                ValidationError("No file uploaded.", code="VALIDATION_ERROR")
            )
        hooks = get_runtime_hooks()
        try:
            file_bytes, source, base_name = parse_and_validate_upload(
                request.files["file"],
                active_settings=hooks.get_settings(),
                record_size=True,
            )
            if source not in IMAGE_MIME_TYPES:
                raise ValidationError(
                    "Image Studio only accepts supported image files.",
                    code="UNSUPPORTED_FORMAT",
                )
            set_log_ctx(source_format=source)

            raw_rot = _parse_optional_int(request.form.get("rotate"), "rotate")
            rotate = 0 if raw_rot is None else (raw_rot % 360)
            crop = _parse_optional_crop(request.form)
            resize_w = _parse_optional_int(request.form.get("width"), "width")
            resize_h = _parse_optional_int(request.form.get("height"), "height")
            keep_aspect = (
                True
                if request.form.get("keep_aspect") is None
                else parse_bool_flag(request.form.get("keep_aspect"))
            )
            flip_h = parse_bool_flag(request.form.get("flip_h"))
            flip_v = parse_bool_flag(request.form.get("flip_v"))
            grayscale = parse_bool_flag(request.form.get("grayscale"))
            strip_metadata = parse_bool_flag(request.form.get("strip_metadata"))
            quality = validate_image_quality(request.form.get("quality"))
            target_format = (
                (request.form.get("target_format") or "keep").strip().lower()
            )
            custom_output = request.form.get("output_name")

            out_bytes, out_ext, mime, stats = edit_image_bytes(
                file_bytes,
                source,
                crop=crop,
                resize_width=resize_w,
                resize_height=resize_h,
                keep_aspect=keep_aspect,
                rotate=rotate,
                flip_h=flip_h,
                flip_v=flip_v,
                grayscale=grayscale,
                quality=quality,
                target_format=target_format,
                strip_metadata=strip_metadata,
            )
            set_log_ctx(target_format=out_ext)
            out_name = apply_custom_output_name(
                f"{base_name}_edited.{out_ext}", custom_output
            )
            resp = build_download_response(out_bytes, out_name, mime)
            resp.headers["X-Original-Size"] = str(stats["original_size"])
            resp.headers["X-Compressed-Size"] = str(stats["output_size"])
            resp.headers["X-Size-Reduction-Pct"] = str(stats["reduction_pct"])
            resp.headers["X-Output-Dimensions"] = f"{stats['width']}x{stats['height']}"
            return resp
        except Exception as exc:
            return map_conversion_exception(exc)

    return bp
