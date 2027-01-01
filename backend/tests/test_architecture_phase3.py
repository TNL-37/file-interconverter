"""Architecture tests verifying blueprints, service helpers, and acyclic imports."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import subprocess
import sys

import pytest
from werkzeug.datastructures import FileStorage, ImmutableMultiDict

import app as app_module
from config import Config
from services import (
    build_batch_manifest,
    managed_spooled_file,
    managed_tempdir,
    parse_bool_flag,
    parse_conversion_options,
    safe_close,
)
from validators import ValidationError

pytestmark = pytest.mark.unit
BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_app_py_stays_slim_and_registers_expected_blueprints():
    app_lines = (BACKEND_DIR / "app.py").read_text(encoding="utf-8").splitlines()
    assert len(app_lines) < 280
    assert callable(app_module.handle_unexpected_exception)
    assert set(app_module.app.blueprints) == {
        "health",
        "formats",
        "convert",
        "batch",
        "merge",
        "pdf_tools",
        "jobs",
        "image_tools",
    }
    rules = {
        (
            rule.rule,
            tuple(
                sorted(m for m in (rule.methods or ()) if m not in ("HEAD", "OPTIONS"))
            ),
        )
        for rule in app_module.app.url_map.iter_rules()
        if rule.endpoint != "static"
    }
    assert rules == {
        ("/health", ("GET",)),
        ("/ready", ("GET",)),
        ("/formats", ("GET",)),
        ("/convert", ("POST",)),
        ("/convert-batch", ("POST",)),
        ("/merge", ("POST",)),
        ("/pdf/compress", ("POST",)),
        ("/pdf/split", ("POST",)),
        ("/pdf/info", ("POST",)),
        ("/pdf/organize", ("POST",)),
        ("/spreadsheet/sheets", ("POST",)),
        ("/jobs/metrics", ("GET",)),
        ("/jobs/convert", ("POST",)),
        ("/jobs/batch", ("POST",)),
        ("/jobs/<job_id>", ("GET",)),
        ("/jobs/<job_id>/cancel", ("POST",)),
        ("/jobs/<job_id>/download", ("GET",)),
        ("/image/edit", ("POST",)),
    }


def test_create_app_factory_returns_isolated_instance():
    cfg = Config.from_env()
    fresh_app, fresh_limiter = app_module.create_app(cfg)
    assert fresh_app is not app_module.app
    assert fresh_limiter is not app_module.limiter
    fresh_app.config["TESTING"] = True
    with fresh_app.test_client() as c:
        resp = c.get("/health")
        assert resp.status_code == 200
        assert resp.get_json() == {"status": "ok"}


def test_modules_import_without_circular_errors():
    modules = [
        "extensions",
        "utilities.filenames",
        "services.cleanup",
        "services.processing",
        "services.archive",
        "services.conversion",
        "routes.health",
        "routes.formats",
        "routes.convert",
        "routes.batch",
        "converters.ocr",
        "converters.spreadsheet",
        "converters.markup",
        "routes.merge",
        "jobs.models",
        "jobs.store",
        "jobs.worker",
        "jobs.service",
        "routes.pdf_tools",
        "routes.jobs",
        "routes.image_tools",
        "app",
    ]
    for mod in modules:
        proc = subprocess.run(
            [sys.executable, "-c", f"import {mod}"],
            cwd=str(BACKEND_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"Failed importing {mod}: {proc.stderr}"


def test_cleanup_helpers_remove_resources_on_exception():
    captured_dir: Path | None = None
    with pytest.raises(RuntimeError):
        with managed_tempdir(prefix="fi_arch_") as tmp:
            captured_dir = Path(tmp)
            (captured_dir / "temp.txt").write_text("x", encoding="utf-8")
            raise RuntimeError("boom")
    assert captured_dir is not None and not captured_dir.exists()

    with managed_spooled_file(max_size=128) as spool:
        spool.write(b"abc")
    assert spool.closed

    class BadCloser:
        def close(self):
            raise OSError("ignore me")

    safe_close(BadCloser())
    safe_close(object())


def test_parse_conversion_options_and_manifest_helpers():
    assert parse_bool_flag("yes") is True
    assert parse_bool_flag("0") is False
    assert parse_bool_flag(None) is False

    form = ImmutableMultiDict(
        [
            ("mode", "high_quality"),
            ("quality", "90"),
            ("ocr_lang", "hin"),
            ("max_dim", "1280"),
            ("strip_metadata", "true"),
            ("rotate", "90"),
            ("output_name", "My File"),
            ("page_range", "1-2"),
        ]
    )
    opts = parse_conversion_options(form, allow_page_range=True, record_log_ctx=False)
    assert opts.mode == "high_quality"
    assert opts.quality == 90
    assert opts.ocr_lang == "hin"
    assert opts.max_dim == 1280
    assert opts.strip_metadata is True
    assert opts.rotate == 90
    assert opts.page_range == "1-2"

    with pytest.raises(ValidationError):
        parse_conversion_options(form, allow_page_range=False, record_log_ctx=False)

    manifest = build_batch_manifest(
        target="pdf", total=1, succeeded=1, failed=0, warning_count=0, items=[]
    )
    assert manifest["target_format"] == "pdf"
    assert manifest["warning_count"] == 0

    fs = FileStorage(stream=BytesIO(b"hi"), filename="a.txt")
    assert fs.filename == "a.txt"
