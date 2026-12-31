"""Unit and API tests for proxy-aware rate limiting."""

from io import BytesIO
import logging

from flask import Flask, request
import pytest

import app as app_module
from rate_limit import (
    configure_proxy_fix,
    derive_client_ip,
    get_client_ip_from_request,
    _normalize_ip,
    extract_retry_after_seconds,
    warn_if_memory_storage,
)


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


@pytest.mark.parametrize(
    "remote_addr,xff,proxy_count,expected",
    [
        # 1 trusted proxy: ignore spoofed left-hand entries, pick rightmost entry.
        ("10.0.0.1", "1.2.3.4, 5.6.7.8, 203.0.113.9", 1, "203.0.113.9"),
        # 2 trusted proxies: pick 2nd entry from the right.
        ("10.0.0.2", "9.9.9.9, 203.0.113.9, 10.0.0.1", 2, "203.0.113.9"),
        # 0 trusted proxies: ignore X-Forwarded-For entirely.
        ("198.51.100.4", "203.0.113.9, 1.2.3.4", 0, "198.51.100.4"),
        # Fewer hops than configured: fall back to remote_addr.
        ("10.0.0.1", "203.0.113.9", 2, "10.0.0.1"),
        # Malformed trusted entry: fall back to remote_addr.
        ("10.0.0.1", "203.0.113.9, not-an-ip", 1, "10.0.0.1"),
        # Empty X-Forwarded-For: fall back to remote_addr.
        ("192.0.2.15", "", 1, "192.0.2.15"),
        # IPv6 canonicalization.
        ("10.0.0.1", "2001:0db8::0001", 1, "2001:db8::1"),
        # Missing remote_addr and XFF.
        (None, None, 1, "unknown"),
    ],
)
def test_derive_client_ip(remote_addr, xff, proxy_count, expected):
    assert derive_client_ip(remote_addr, xff, proxy_count) == expected


@pytest.mark.parametrize(
    "proxy_count,xff,expected",
    [
        (0, "1.1.1.1, 203.0.113.42", "10.0.0.99"),
        (1, "1.1.1.1, 203.0.113.42", "203.0.113.42"),
        (2, "1.1.1.1, 203.0.113.42, 172.16.0.5", "203.0.113.42"),
    ],
)
def test_proxy_fix_blocks_spoofed_xff(proxy_count, xff, expected):
    mini_app = Flask(__name__)
    configure_proxy_fix(mini_app, proxy_count)

    @mini_app.route("/ip")
    def ip_view():
        return {
            "remote_addr": request.remote_addr,
            "key": get_client_ip_from_request(request, proxy_count),
        }

    with mini_app.test_client() as mini_client:
        resp = mini_client.get(
            "/ip",
            environ_base={"REMOTE_ADDR": "10.0.0.99"},
            headers={"X-Forwarded-For": xff},
        )
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["key"] == expected
    assert body["remote_addr"] == expected


def test_warn_if_memory_storage_logs_warning_and_skips_redis(caplog):
    test_logger = logging.getLogger("test-rate-limit")
    with caplog.at_level(logging.WARNING, logger="test-rate-limit"):
        warned_mem = warn_if_memory_storage("memory://", test_logger)
        warned_redis = warn_if_memory_storage("rediss://localhost:6379/0", test_logger)

    assert warned_mem is True
    assert warned_redis is False
    assert len(caplog.records) == 1
    assert "RATELIMIT_STORAGE_URI" in caplog.records[0].message


def test_api_rate_limit_ignores_spoofed_xff_and_sets_retry_after(client):
    real_ip = "203.0.113.10"
    for i in range(20):
        resp = client.post(
            "/convert",
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
            headers={"X-Forwarded-For": f"192.0.2.{i + 1}, {real_ip}"},
            data={
                "file": (BytesIO(b"hello"), "note.txt"),
                "target_format": "txt",
            },
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200

    # 21st request with a fresh spoofed prefix must still hit 429.
    blocked = client.post(
        "/convert",
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
        headers={"X-Forwarded-For": f"198.51.100.250, {real_ip}"},
        data={
            "file": (BytesIO(b"hello"), "note.txt"),
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert blocked.status_code == 429
    body = blocked.get_json()
    assert body["error"]["code"] == "RATE_LIMITED"
    assert "Retry-After" in blocked.headers
    assert int(blocked.headers["Retry-After"]) >= 1

    # Different real rightmost IP is not blocked.
    other_ip = client.post(
        "/convert",
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
        headers={"X-Forwarded-For": "198.51.100.7"},
        data={
            "file": (BytesIO(b"hello"), "note.txt"),
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert other_ip.status_code == 200

    # /formats uses a separate limit bucket for the same IP.
    formats_resp = client.get(
        "/formats",
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
        headers={"X-Forwarded-For": real_ip},
    )
    assert formats_resp.status_code == 200

    # /health stays exempt even when /convert is rate-limited.
    health_resp = client.get(
        "/health",
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
        headers={"X-Forwarded-For": real_ip},
    )
    assert health_resp.status_code == 200


def test_normalize_ip_whitespace_returns_none():
    assert _normalize_ip("   ") is None
    assert _normalize_ip("") is None


def test_extract_retry_after_seconds_fallbacks():
    class HeaderErr:
        def __init__(self, headers):
            self._headers = headers

        def get_headers(self):
            return self._headers

    assert extract_retry_after_seconds(HeaderErr([("Retry-After", "4.2")])) == 5

    class LimitGranularity:
        def get_expiry(self):
            return 12.1

    class LimitObj:
        limit = LimitGranularity()

    class BadHeaderWithLimitErr(HeaderErr):
        limit = LimitObj()

    assert (
        extract_retry_after_seconds(
            BadHeaderWithLimitErr([("Retry-After", "not-a-number")])
        )
        == 13
    )

    class ResetResponse:
        def __init__(self, reset_val):
            self.headers = {"X-RateLimit-Reset": reset_val}

    class ResetErr:
        response = ResetResponse(str(10**12))

    assert extract_retry_after_seconds(ResetErr()) > 60

    class BrokenLimitGranularity:
        def get_expiry(self):
            return "not-a-number"

    class BrokenLimit:
        limit = BrokenLimitGranularity()

    class FallbackErr:
        limit = BrokenLimit()
        response = ResetResponse("invalid")

    assert extract_retry_after_seconds(FallbackErr(), default_seconds=17) == 17
