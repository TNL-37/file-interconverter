"""Unit tests for C8 GET /ready engine availability probe."""

from __future__ import annotations

from dataclasses import replace

import pytest

import app as app_module

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client


def test_ready_returns_200_when_enabled_engines_available(client, monkeypatch):
    monkeypatch.setattr(app_module.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(app_module.importlib.util, "find_spec", lambda _name: object())
    resp = client.get("/ready")
    assert resp.status_code == 200
    assert resp.get_json() == {
        "status": "ready",
        "checks": {"libreoffice": True, "ocr": True, "pdf2docx": True},
    }
    assert "/usr/bin" not in resp.get_data(as_text=True)
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Request-ID")


def test_ready_returns_503_when_enabled_engine_missing(client, monkeypatch):
    monkeypatch.setattr(
        app_module.shutil,
        "which",
        lambda name: "/usr/bin/tesseract" if name == "tesseract" else None,
    )
    monkeypatch.setattr(app_module.importlib.util, "find_spec", lambda _name: object())
    resp = client.get("/ready")
    assert resp.status_code == 503
    assert resp.get_json() == {
        "status": "degraded",
        "checks": {"libreoffice": False, "ocr": True, "pdf2docx": True},
    }


def test_ready_skips_disabled_features(client, monkeypatch):
    monkeypatch.setattr(app_module.shutil, "which", lambda _name: None)
    monkeypatch.setattr(app_module.importlib.util, "find_spec", lambda _name: None)
    monkeypatch.setattr(
        app_module,
        "settings",
        replace(
            app_module.settings,
            feature_libreoffice=False,
            feature_ocr=False,
            feature_pdf2docx=False,
        ),
    )
    resp = client.get("/ready")
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "ready", "checks": {}}
