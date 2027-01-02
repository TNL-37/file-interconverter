"""Unit tests verifying Phase 7 streaming, caching, and spreadsheet cell caps."""

from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import tempfile
import zipfile

import openpyxl
import pytest

import app as app_module
from converters import registry, spreadsheet
from services.processing import build_stream_download_response
from validators import ValidationError

pytestmark = pytest.mark.unit


@pytest.fixture()
def client():
    app_module.app.config["TESTING"] = True
    app_module.limiter.reset()
    with app_module.app.test_client() as test_client:
        yield test_client
    app_module.limiter.reset()


def test_build_stream_download_response_sets_headers_and_closes_spool():
    spool = tempfile.SpooledTemporaryFile(max_size=16)
    spool.write(b"streamed-payload-1234567890")
    with app_module.app.test_request_context("/download"):
        resp = build_stream_download_response(spool, "out.txt", "text/plain")
        assert resp.headers["Content-Length"] == str(
            len(b"streamed-payload-1234567890")
        )
        assert resp.headers["Cache-Control"] == "no-store"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert 'filename="out.txt"' in resp.headers["Content-Disposition"]
        assert resp.direct_passthrough is True
        assert b"".join(resp.response) == b"streamed-payload-1234567890"
        assert not spool.closed
        resp.close()
        assert spool.closed


def test_convert_batch_streams_valid_zip_with_manifest(client):
    resp = client.post(
        "/convert-batch",
        data={
            "files": [
                (BytesIO(b"hello one"), "a.txt"),
                (BytesIO(b"hello two"), "b.txt"),
            ],
            "target_format": "txt",
        },
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "no-store"
    assert int(resp.headers["Content-Length"]) == len(resp.data)
    with zipfile.ZipFile(BytesIO(resp.data)) as zf:
        names = set(zf.namelist())
        assert names == {"a.txt", "b.txt", "manifest.json"}
    resp.close()


def test_formats_payload_cache_hits_and_invalidates_on_config_change(
    client, monkeypatch
):
    registry.reset_formats_cache()
    r1 = client.get("/formats")
    r2 = client.get("/formats")
    assert r1.status_code == 200 and r2.status_code == 200
    assert r1.headers["Cache-Control"] == "no-store"
    assert r1.get_json() == r2.get_json()
    stats = registry.get_formats_cache_stats()
    assert stats["misses"] == 1
    assert stats["hits"] == 1

    # Changing settings invalidates cache immediately
    new_cfg = replace(
        registry.settings, max_file_size_mb=registry.settings.max_file_size_mb + 1
    )
    monkeypatch.setattr(registry, "settings", new_cfg)
    r3 = client.get("/formats")
    assert r3.status_code == 200
    assert r3.get_json()["limits"]["max_file_size_mb"] == new_cfg.max_file_size_mb
    assert registry.get_formats_cache_stats()["misses"] == 2
    registry.reset_formats_cache()


def test_xlsx_has_formulas_detection_and_cell_cap(monkeypatch):
    # Plain workbook without formulas skips wb_formulas
    wb_plain = openpyxl.Workbook()
    ws_p = wb_plain.active
    ws_p.append(["a", "b"])
    ws_p.append([1, 2])
    b_plain = BytesIO()
    wb_plain.save(b_plain)
    wb_plain.close()
    assert spreadsheet._xlsx_has_formulas(b_plain.getvalue()) is False

    calls = {"count": 0}
    orig_load = openpyxl.load_workbook

    def counting_load(*args, **kwargs):
        calls["count"] += 1
        return orig_load(*args, **kwargs)

    monkeypatch.setattr(spreadsheet.openpyxl, "load_workbook", counting_load)
    sheets, missing = spreadsheet._read_xlsx_sheets(
        b_plain.getvalue(), formula_mode="values"
    )
    assert calls["count"] == 1
    assert missing is False
    assert sheets["Sheet"][1] == [1, 2]

    # Workbook with formula triggers detection & second pass
    wb_f = openpyxl.Workbook()
    ws_f = wb_f.active
    ws_f.append(["x", "y"])
    ws_f.append([3, "=A2*2"])
    b_f = BytesIO()
    wb_f.save(b_f)
    wb_f.close()
    assert spreadsheet._xlsx_has_formulas(b_f.getvalue()) is True

    # Namespaced XML <x:f> detection
    ns_buf = BytesIO()
    with zipfile.ZipFile(ns_buf, "w") as zf:
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            b"<x:worksheet><x:c><x:f>1+1</x:f></x:c></x:worksheet>",
        )
    assert spreadsheet._xlsx_has_formulas(ns_buf.getvalue()) is True

    # Hard cell cap rejects overly large sheets even within row/col individual limits
    capped_cfg = replace(spreadsheet.settings, max_spreadsheet_cells=3)
    monkeypatch.setattr(spreadsheet, "settings", capped_cfg)
    with pytest.raises(ValidationError) as exc_info:
        spreadsheet._read_xlsx_sheets(b_plain.getvalue(), formula_mode="values")
    assert exc_info.value.code == "VALIDATION_ERROR"
