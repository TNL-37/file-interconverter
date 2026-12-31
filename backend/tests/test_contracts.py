"""Contract tests catching drift across logging, error docs, and env templates."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re

import pytest

import app as app_module
import errors
import observability

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]
SENSITIVE_KEYS = {
    "password",
    "output_name",
    "filename",
    "authorization",
    "token",
    "secret",
}


def test_log_context_keys_are_registered_in_observability():
    event_keys = set(observability._EVENT_KEYS)
    missing = app_module._ALLOWED_CTX_KEYS - event_keys
    assert not missing, (
        f"Keys allowed in app.py but dropped in observability.py: {missing}"
    )
    assert app_module._ALLOWED_CTX_KEYS.isdisjoint(SENSITIVE_KEYS)
    assert event_keys.isdisjoint(SENSITIVE_KEYS)


def test_json_log_formatter_emits_option_keys_and_drops_sensitive_keys():
    record = logging.LogRecord(
        name=observability.APP_LOGGER_NAME,
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="request_completed",
        args=(),
        exc_info=None,
    )
    record.event = {
        "mode": "ocr",
        "quality": 80,
        "ocr_lang": "hin",
        "password": "super-secret-password",
        "output_name": "private-report.pdf",
    }
    raw = observability.JsonLogFormatter().format(record)
    payload = json.loads(raw)
    assert payload["mode"] == "ocr"
    assert payload["quality"] == 80
    assert payload["ocr_lang"] == "hin"
    assert "password" not in payload
    assert "output_name" not in payload
    assert "super-secret-password" not in raw
    assert "private-report.pdf" not in raw


def test_error_catalog_codes_are_documented_in_design_md():
    design_text = (REPO_ROOT / "docs" / "DESIGN.md").read_text(encoding="utf-8")
    missing = [code for code in errors.ERROR_CATALOG if f"`{code}`" not in design_text]
    assert not missing, f"Error codes missing from docs/DESIGN.md: {missing}"


def test_env_example_documents_all_config_and_gunicorn_env_vars():
    config_src = (BACKEND_DIR / "config.py").read_text(encoding="utf-8")
    gunicorn_src = (BACKEND_DIR / "gunicorn.conf.py").read_text(encoding="utf-8")
    env_example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")

    expected = set(
        re.findall(r'_env_(?:int|float|bool|str|list)\("([A-Z0-9_]+)"', config_src)
    )
    expected.update(re.findall(r'_int_env\("([A-Z0-9_]+)"', gunicorn_src))
    expected.update(re.findall(r'os\.environ\.get\(\s*"([A-Z0-9_]+)"', gunicorn_src))

    documented = set(re.findall(r"^(?:#\s*)?([A-Z0-9_]+)=", env_example, re.MULTILINE))
    missing = sorted(expected - documented)
    assert not missing, f"Env vars missing from backend/.env.example: {missing}"


def test_finalize_forwards_all_allowed_ctx_keys():
    fixed_ctx_keys = {
        "source_format",
        "target_format",
        "size_bucket",
        "outcome",
        "error_code",
    }
    forwarded = fixed_ctx_keys | set(app_module._OPTIONAL_LOG_CTX_KEYS)
    missing = app_module._ALLOWED_CTX_KEYS - forwarded
    assert not missing, (
        f"Keys allowed in app.py but not forwarded in finalize_response_and_log: {missing}"
    )
