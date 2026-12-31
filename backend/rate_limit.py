"""Proxy-aware client IP derivation and rate-limit helpers."""

from __future__ import annotations

import ipaddress
import logging
import math
import time
from typing import Any

from flask import Flask, Request
from werkzeug.middleware.proxy_fix import ProxyFix

MEMORY_STORAGE_SCHEME = "memory://"


def _normalize_ip(raw: str | None) -> str | None:
    """Validate and canonicalize an IPv4 or IPv6 address string."""
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def derive_client_ip(
    remote_addr: str | None,
    x_forwarded_for: str | None,
    trusted_proxy_count: int,
) -> str:
    """Derive the client IP without trusting spoofed X-Forwarded-For prefixes.

    Behind ``trusted_proxy_count`` reverse proxies, only the rightmost
    ``trusted_proxy_count`` entries are treated as proxy-appended. Any leftmost
    entries injected by the client are ignored. If fewer hops are present than
    configured, ``remote_addr`` is used instead.
    """
    fallback = _normalize_ip(remote_addr) or "unknown"
    if trusted_proxy_count <= 0 or not x_forwarded_for:
        return fallback

    parts = [part.strip() for part in x_forwarded_for.split(",") if part.strip()]
    if len(parts) < trusted_proxy_count:
        return fallback

    candidate = _normalize_ip(parts[-trusted_proxy_count])
    return candidate if candidate is not None else fallback


def get_client_ip_from_request(req: Request, trusted_proxy_count: int) -> str:
    """Extract the client IP from a Flask request using trusted proxy depth."""
    orig = req.environ.get("werkzeug.proxy_fix.orig")
    remote_addr = (
        orig.get("REMOTE_ADDR")
        if isinstance(orig, dict) and "REMOTE_ADDR" in orig
        else req.remote_addr
    )
    xff = req.headers.get("X-Forwarded-For")
    return derive_client_ip(remote_addr, xff, trusted_proxy_count)


def configure_proxy_fix(flask_app: Flask, trusted_proxy_count: int) -> None:
    """Wrap the Flask WSGI app with Werkzeug ProxyFix when proxies are trusted."""
    if trusted_proxy_count <= 0:
        return
    flask_app.wsgi_app = ProxyFix(  # type: ignore[method-assign]
        flask_app.wsgi_app,
        x_for=trusted_proxy_count,
        x_proto=trusted_proxy_count,
        x_host=trusted_proxy_count,
        x_port=0,
        x_prefix=0,
    )


def warn_if_memory_storage(storage_uri: str, log: logging.Logger) -> bool:
    """Log a startup warning when rate limiting uses per-worker memory storage."""
    if storage_uri.strip().lower().startswith(MEMORY_STORAGE_SCHEME):
        log.warning(
            "Rate limiting is using per-worker memory storage (%s). "
            "Limits are not shared across workers or instances. "
            "Set RATELIMIT_STORAGE_URI to a Redis/Upstash URI in production.",
            MEMORY_STORAGE_SCHEME,
        )
        return True
    return False


def extract_retry_after_seconds(err: Any, default_seconds: int = 60) -> int:
    """Return a positive integer Retry-After delay from a Flask-Limiter 429 error."""
    get_headers = getattr(err, "get_headers", None)
    if callable(get_headers):
        for name, value in get_headers():
            if name.lower() == "retry-after":
                try:
                    return max(1, int(math.ceil(float(value))))
                except (TypeError, ValueError):
                    break

    limit = getattr(err, "limit", None)
    if limit is not None:
        granularity = getattr(limit, "limit", None)
        get_expiry = getattr(granularity, "get_expiry", None)
        if callable(get_expiry):
            try:
                return max(1, int(math.ceil(float(get_expiry()))))
            except (TypeError, ValueError):
                pass

    response = getattr(err, "response", None)
    if response is not None:
        reset_raw = response.headers.get("X-RateLimit-Reset")
        if reset_raw:
            try:
                return max(1, int(math.ceil(float(reset_raw) - time.time())))
            except (TypeError, ValueError):
                pass

    return max(1, default_seconds)
