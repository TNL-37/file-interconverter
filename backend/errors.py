"""Stable API error catalog and JSON response builder."""

from __future__ import annotations

from flask import Response, jsonify

# Maps every documented error code -> (default HTTP status, safe client message).
ERROR_CATALOG: dict[str, tuple[int, str]] = {
    "VALIDATION_ERROR": (400, "Invalid request."),
    "UNSUPPORTED_FORMAT": (400, "Unsupported file format."),
    "CONTENT_MISMATCH": (
        400,
        "Uploaded file content does not match its declared format.",
    ),
    "ZIP_BOMB": (400, "Archive rejected for safety reasons."),
    "PDF_PASSWORD_REQUIRED": (
        400,
        "This PDF is password-protected.",
    ),
    "PDF_PASSWORD_INVALID": (
        400,
        "The provided PDF password is invalid.",
    ),
    "TOO_MANY_PAGES": (400, "PDF exceeds the maximum allowed page count."),
    "FILE_TOO_LARGE": (413, "Upload exceeds the maximum allowed size."),
    "NOT_FOUND": (404, "The requested resource was not found."),
    "METHOD_NOT_ALLOWED": (405, "HTTP method is not allowed for this endpoint."),
    "RATE_LIMITED": (
        429,
        "Too many requests. Please wait a moment and try again.",
    ),
    "SERVICE_BUSY": (
        503,
        "Conversion service is busy. Please retry shortly.",
    ),
    "TIMEOUT": (504, "The operation timed out. Try a smaller file."),
    "CONVERSION_FAILED": (
        500,
        "Conversion failed due to an internal error.",
    ),
    "FORBIDDEN": (403, "You do not have permission to access this job."),
    "JOB_EXPIRED": (410, "This job result has expired and was cleaned up."),
    "QUEUE_DISABLED": (503, "Asynchronous processing is not enabled on this server."),
    "INTERNAL_ERROR": (500, "An internal server error occurred."),
}


def resolve_error(code: str, message: str | None = None) -> tuple[str, int, str]:
    """Normalize an error code to a catalog entry and safe client message."""
    if code in ERROR_CATALOG:
        status, default_msg = ERROR_CATALOG[code]
        safe_code = code
    else:
        status, default_msg = ERROR_CATALOG["INTERNAL_ERROR"]
        safe_code = "INTERNAL_ERROR"

    safe_message = (
        message.strip() if isinstance(message, str) and message.strip() else default_msg
    )
    return safe_code, status, safe_message


def error_response(
    code: str,
    message: str | None = None,
    *,
    status: int | None = None,
    retry_after: int | None = None,
) -> tuple[Response, int]:
    """Build a JSON response following the stable error envelope."""
    safe_code, default_status, safe_message = resolve_error(code, message)
    http_status = status if status is not None else default_status
    resp = jsonify({"error": {"code": safe_code, "message": safe_message}})
    if retry_after is not None:
        resp.headers["Retry-After"] = str(max(1, int(retry_after)))
    return resp, http_status
