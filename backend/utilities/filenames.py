"""Safe ASCII download names, Unicode ZIP names, and collision-free naming."""

from __future__ import annotations

from collections.abc import Collection
import re
import unicodedata

MAX_STEM_LENGTH = 100
MAX_EXT_LENGTH = 16
RESERVED_ZIP_NAMES: frozenset[str] = frozenset({"manifest.json"})

_UNSAFE_STEM_RE = re.compile(r"[^A-Za-z0-9_-]+")
_UNSAFE_EXT_RE = re.compile(r"[^A-Za-z0-9]+")
_CTRL_AND_BIDI_RE = re.compile(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]+")
_WINDOWS_RESERVED_STEMS: frozenset[str] = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)


def _strip_path_and_controls(filename: str) -> str:
    cleaned = filename.replace("\\", "/").split("/")[-1]
    cleaned = _CTRL_AND_BIDI_RE.sub("_", cleaned).strip()
    return cleaned


def _split_name(cleaned: str) -> tuple[str, str]:
    if "." in cleaned:
        raw_stem, raw_ext = cleaned.rsplit(".", 1)
    else:
        raw_stem, raw_ext = cleaned, ""
    return raw_stem, raw_ext


def _safe_unicode_stem(raw_stem: str, max_len: int = MAX_STEM_LENGTH) -> str:
    normalized = unicodedata.normalize("NFC", raw_stem)
    out: list[str] = []
    for ch in normalized:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N", "M") or ch in ("_", "-", "."):
            out.append(ch)
        else:
            out.append("_")
    stem = "".join(out)
    stem = re.sub(r"\.{2,}", "_", stem)
    stem = re.sub(r"_{2,}", "_", stem)
    stem = stem.strip("._- ")
    if len(stem) > max_len:
        stem = stem[:max_len].rstrip("._- ")
    if stem.casefold() in _WINDOWS_RESERVED_STEMS:
        stem = f"_{stem}"[:max_len]
    return stem


def sanitize_download_filename(filename: str, fallback: str = "output") -> str:
    """Return a safe ASCII filename free of path separators and header controls."""
    cleaned = _strip_path_and_controls(filename)
    raw_stem, raw_ext = _split_name(cleaned)
    safe_stem = _UNSAFE_STEM_RE.sub("_", raw_stem).strip("._-")[:MAX_STEM_LENGTH]
    safe_ext = _UNSAFE_EXT_RE.sub("", raw_ext.lower())[:MAX_EXT_LENGTH]
    if not safe_stem:
        safe_stem = fallback
    return f"{safe_stem}.{safe_ext}" if safe_ext else safe_stem


def sanitize_zip_filename(
    filename: str,
    fallback: str = "output",
    *,
    max_stem_len: int = MAX_STEM_LENGTH,
) -> str:
    """Return a safe Unicode-preserving ZIP entry name keeping multi-dot stems."""
    cleaned = _strip_path_and_controls(filename)
    raw_stem, raw_ext = _split_name(cleaned)
    safe_stem = _safe_unicode_stem(raw_stem, max_len=max_stem_len)
    safe_ext = _UNSAFE_EXT_RE.sub("", raw_ext.lower())[:MAX_EXT_LENGTH]
    if not safe_stem:
        safe_stem = _safe_unicode_stem(fallback, max_len=max_stem_len) or "output"
    return f"{safe_stem}.{safe_ext}" if safe_ext else safe_stem


def apply_custom_output_name(default_filename: str, raw_custom_name: str | None) -> str:
    """Apply a sanitized custom output stem while preserving the server extension."""
    if raw_custom_name is None or not raw_custom_name.strip():
        return default_filename
    safe_default = sanitize_download_filename(default_filename)
    ext = safe_default.rsplit(".", 1)[1] if "." in safe_default else ""
    cleaned = _strip_path_and_controls(raw_custom_name)
    if ext and cleaned.lower().endswith(f".{ext}"):
        cleaned = cleaned[: -(len(ext) + 1)]
    safe_stem = _UNSAFE_STEM_RE.sub("_", cleaned).strip("._-")[:MAX_STEM_LENGTH]
    if not safe_stem:
        return safe_default
    return f"{safe_stem}.{ext}" if ext else safe_stem


def unique_filename(
    candidate: str,
    used_names_lower: set[str],
    *,
    fallback: str = "output",
    reserved: Collection[str] = RESERVED_ZIP_NAMES,
    allow_unicode: bool = True,
    max_stem_len: int = MAX_STEM_LENGTH,
) -> str:
    """Return a genuinely unique filename under case-insensitive comparison.

    Tracks reserved names and previous outputs using ``str.casefold()``, retries
    with numeric suffixes until unique, preserves the extension, and enforces
    ``max_stem_len``. Updates ``used_names_lower`` in place with the chosen key.
    """
    sanitizer = sanitize_zip_filename if allow_unicode else sanitize_download_filename
    base_name = (
        sanitizer(candidate, fallback=fallback, max_stem_len=max_stem_len)
        if allow_unicode
        else sanitizer(candidate, fallback=fallback)
    )
    blocked = {name.casefold() for name in reserved}

    def _is_taken(name: str) -> bool:
        folded = name.casefold()
        return folded in blocked or folded in used_names_lower

    if not _is_taken(base_name):
        used_names_lower.add(base_name.casefold())
        return base_name

    if "." in base_name:
        stem, ext = base_name.rsplit(".", 1)
    else:
        stem, ext = base_name, ""

    counter = 2
    while True:
        suffix = f"_{counter}"
        trim_limit = max(1, max_stem_len - len(suffix))
        trimmed_stem = stem[:trim_limit].rstrip("._- ")
        if not trimmed_stem:
            fb = (
                _safe_unicode_stem(fallback, max_len=trim_limit)
                if allow_unicode
                else fallback[:trim_limit]
            )
            trimmed_stem = fb or "output"
        attempt_stem = f"{trimmed_stem}{suffix}"
        attempt = f"{attempt_stem}.{ext}" if ext else attempt_stem
        if not _is_taken(attempt):
            used_names_lower.add(attempt.casefold())
            return attempt
        counter += 1
