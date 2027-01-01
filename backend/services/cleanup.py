"""Deterministic resource and temporary storage cleanup helpers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import shutil
import tempfile
from typing import Any

DEFAULT_SPOOL_MAX_BYTES = 8 * 1024 * 1024


def safe_close(obj: Any) -> None:
    """Close a file, image, or native document handle without masking errors."""
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


@contextmanager
def managed_tempdir(prefix: str = "fi_") -> Iterator[str]:
    """Yield a temporary directory that is always removed on exit."""
    path = tempfile.mkdtemp(prefix=prefix)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@contextmanager
def managed_spooled_file(
    max_size: int = DEFAULT_SPOOL_MAX_BYTES,
) -> Iterator[tempfile.SpooledTemporaryFile[bytes]]:
    """Yield a SpooledTemporaryFile that is always closed on exit."""
    spool: tempfile.SpooledTemporaryFile[bytes] = tempfile.SpooledTemporaryFile(
        max_size=max_size
    )
    try:
        yield spool
    finally:
        safe_close(spool)
