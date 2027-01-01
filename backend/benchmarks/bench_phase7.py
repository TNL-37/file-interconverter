"""Reproducible resource & latency benchmarks for Phase 7 optimizations."""

from __future__ import annotations

import base64
from io import BytesIO
import json
from pathlib import Path
import random
import sys
import time
import tracemalloc

import openpyxl
from werkzeug.datastructures import FileStorage

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _ensure_backend_path() -> None:
    backend_str = str(BACKEND_DIR)
    if backend_str not in sys.path:
        sys.path.insert(0, backend_str)


def _rss_peak_mb() -> float:
    try:
        if sys.platform == "win32":
            import ctypes
            from ctypes import wintypes

            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", wintypes.DWORD),
                    ("PageFaultCount", wintypes.DWORD),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.argtypes = []
            k32.GetCurrentProcess.restype = wintypes.HANDLE

            psapi = ctypes.WinDLL("psapi", use_last_error=True)
            psapi.GetProcessMemoryInfo.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                wintypes.DWORD,
            ]
            psapi.GetProcessMemoryInfo.restype = wintypes.BOOL

            pmc = PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(pmc)
            proc = k32.GetCurrentProcess()
            if psapi.GetProcessMemoryInfo(proc, ctypes.byref(pmc), pmc.cb):
                return round(pmc.PeakWorkingSetSize / (1024 * 1024), 2)
        else:
            import resource

            rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            if sys.platform == "darwin":
                return round(rss_kb / (1024 * 1024), 2)
            return round(rss_kb / 1024.0, 2)
    except Exception:
        pass
    return 0.0


def _drain_response(resp) -> int:
    total = 0
    for chunk in resp.response:
        total += len(chunk)
    return total


def bench_formats_cache(iterations: int = 200) -> dict[str, float | int]:
    from converters import registry

    t0 = time.perf_counter()
    for _ in range(iterations):
        _ = json.dumps(registry.get_formats_payload(), separators=(",", ":"))
    uncached_ms = (time.perf_counter() - t0) * 1000.0

    registry.reset_formats_cache()
    t1 = time.perf_counter()
    for _ in range(iterations):
        _ = registry.get_formats_payload_json()
    cached_ms = (time.perf_counter() - t1) * 1000.0
    return {
        "iterations": iterations,
        "uncached_ms": round(uncached_ms, 2),
        "cached_ms": round(cached_ms, 2),
        "speedup_x": round(uncached_ms / max(cached_ms, 0.01), 1),
    }


def bench_batch_streaming() -> dict[str, float | int]:
    from app import app
    from config import settings
    from converters import convert_file
    from services.archive import create_batch_archive, create_batch_archive_stream
    from services.processing import (
        ConversionOptions,
        build_download_response,
        build_stream_download_response,
    )

    # Valid ASCII base64 text (no NUL bytes): 4 x 4.0 MB = 16 MB input -> ~12 MB ZIP (> 8 MB spool cap)
    rng = random.Random(42)
    raw_per_file = 3_000_000
    payloads = [base64.b64encode(rng.randbytes(raw_per_file)) for _ in range(4)]
    total_input_bytes = sum(len(b) for b in payloads)
    uploads = [
        (FileStorage(stream=BytesIO(blob), filename=f"blob_{i}.txt"), blob)
        for i, blob in enumerate(payloads)
    ]
    opts = ConversionOptions()

    with app.test_request_context("/convert-batch", method="POST"):
        tracemalloc.start()
        t0 = time.perf_counter()
        res_buf = create_batch_archive(
            uploads,
            target="txt",
            options=opts,
            active_settings=settings,
            convert_fn=convert_file,
        )
        r_buf = build_download_response(res_buf.zip_bytes, "out.zip", "application/zip")
        try:
            buf_size = _drain_response(r_buf)
        finally:
            r_buf.close()
        buf_ms = (time.perf_counter() - t0) * 1000.0
        _, buf_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

        tracemalloc.start()
        t1 = time.perf_counter()
        res_str = create_batch_archive_stream(
            uploads,
            target="txt",
            options=opts,
            active_settings=settings,
            convert_fn=convert_file,
        )
        r_str = build_stream_download_response(
            res_str.zip_spool, "out.zip", "application/zip"
        )
        try:
            str_size = _drain_response(r_str)
        finally:
            r_str.close()
        str_ms = (time.perf_counter() - t1) * 1000.0
        _, str_peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()

    assert res_buf.succeeded == 4 and res_buf.failed == 0, f"buffered failed: {res_buf}"
    assert res_str.succeeded == 4 and res_str.failed == 0, f"streamed failed: {res_str}"
    assert buf_size == str_size > 8 * 1024 * 1024, f"unexpected zip size: {str_size}"
    return {
        "succeeded": res_str.succeeded,
        "input_mb": round(total_input_bytes / (1024 * 1024), 2),
        "zip_mb": round(str_size / (1024 * 1024), 2),
        "buffered_ms": round(buf_ms, 2),
        "buffered_py_peak_mb": round(buf_peak / (1024 * 1024), 2),
        "streamed_ms": round(str_ms, 2),
        "streamed_py_peak_mb": round(str_peak / (1024 * 1024), 2),
        "delta_py_peak_pct": round(
            ((str_peak - buf_peak) / max(buf_peak, 1)) * 100.0, 1
        ),
    }


def bench_xlsx_single_pass() -> dict[str, float | int]:
    from converters import spreadsheet

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Bench"
    ws.append([f"col_{c}" for c in range(12)])
    for r in range(2000):
        ws.append(
            [f"row_{r}" if c == 0 else (None if c == 11 else r + c) for c in range(12)]
        )
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    xlsx_bytes = buf.getvalue()

    tracemalloc.start()
    t0 = time.perf_counter()
    wb_v = openpyxl.load_workbook(BytesIO(xlsx_bytes), read_only=True, data_only=True)
    wb_f = openpyxl.load_workbook(BytesIO(xlsx_bytes), read_only=True, data_only=False)
    for row_v, row_f in zip(
        wb_v["Bench"].iter_rows(values_only=True),
        wb_f["Bench"].iter_rows(values_only=True),
    ):
        _ = (row_v, row_f)
    wb_v.close()
    wb_f.close()
    double_ms = (time.perf_counter() - t0) * 1000.0
    _, double_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    tracemalloc.start()
    t1 = time.perf_counter()
    assert spreadsheet._xlsx_has_formulas(xlsx_bytes) is False
    sheets, missing = spreadsheet._read_xlsx_sheets(xlsx_bytes, formula_mode="values")
    assert len(sheets["Bench"]) == 2001 and missing is False
    opt_ms = (time.perf_counter() - t1) * 1000.0
    _, opt_peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    return {
        "rows": 2000,
        "cols": 12,
        "double_open_ms": round(double_ms, 2),
        "double_open_py_peak_mb": round(double_peak / (1024 * 1024), 2),
        "optimized_ms": round(opt_ms, 2),
        "optimized_py_peak_mb": round(opt_peak / (1024 * 1024), 2),
        "speedup_pct": round(((double_ms - opt_ms) / max(double_ms, 0.01)) * 100.0, 1),
    }


def main() -> None:
    _ensure_backend_path()
    results = {
        "formats_cache": bench_formats_cache(),
        "batch_streaming": bench_batch_streaming(),
        "xlsx_single_pass": bench_xlsx_single_pass(),
        "process_peak_wset_mb": _rss_peak_mb(),
    }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
