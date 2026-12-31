"""Gunicorn configuration tuned for bounded memory and safe worker timeouts."""

from __future__ import annotations

import os


def _int_env(name: str, default: int, min_value: int = 0) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(min_value, int(raw.strip()))
    except ValueError:
        return default


bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = _int_env("GUNICORN_WORKERS", 2, min_value=1)
threads = _int_env("GUNICORN_THREADS", 4, min_value=1)
worker_class = "gthread"

# Kept above default BATCH_BUDGET_SEC/MERGE_BUDGET_SEC (100s) and LibreOffice timeout (90s).
timeout = _int_env("GUNICORN_TIMEOUT", 120, min_value=30)
graceful_timeout = _int_env("GUNICORN_GRACEFUL_TIMEOUT", 30, min_value=5)
keepalive = _int_env("GUNICORN_KEEPALIVE", 5, min_value=1)

# Periodically recycle workers to bound native library memory growth.
max_requests = _int_env("GUNICORN_MAX_REQUESTS", 200, min_value=0)
max_requests_jitter = _int_env("GUNICORN_MAX_REQUESTS_JITTER", 50, min_value=0)

_default_tmp_dir = "/dev/shm" if os.path.isdir("/dev/shm") else None
worker_tmp_dir = os.environ.get("GUNICORN_WORKER_TMP_DIR", "") or _default_tmp_dir

errorlog = "-"
capture_output = True
