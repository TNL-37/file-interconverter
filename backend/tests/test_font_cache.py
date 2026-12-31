"""Unit tests for B12 thread-safe cached font resolution."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from reportlab.pdfbase import pdfmetrics

from converters import text as text_module


def test_register_unicode_font_caches_missing_lookup(monkeypatch):
    text_module.reset_font_cache()
    calls = 0

    def fake_exists(_path: str) -> bool:
        nonlocal calls
        calls += 1
        return False

    monkeypatch.setattr(text_module, "_UNICODE_CANDIDATES", ("/missing/font-a.ttf",))
    monkeypatch.setattr(pdfmetrics, "getRegisteredFontNames", lambda: [])
    monkeypatch.setattr(text_module.os.path, "exists", fake_exists)

    assert text_module.register_unicode_font() == "Helvetica"
    assert text_module.register_unicode_font() == "Helvetica"
    assert calls == 1


def test_register_devanagari_font_caches_missing_lookup(monkeypatch):
    text_module.reset_font_cache()
    calls = 0

    def fake_exists(_path: str) -> bool:
        nonlocal calls
        calls += 1
        return False

    monkeypatch.setattr(
        text_module,
        "_DEVANAGARI_CANDIDATES",
        (("/missing/deva-a.ttf", None),),
    )
    monkeypatch.setattr(pdfmetrics, "getRegisteredFontNames", lambda: [])
    monkeypatch.setattr(text_module.os.path, "exists", fake_exists)

    assert text_module.register_devanagari_font() is None
    assert text_module.register_devanagari_font() is None
    assert calls == 1


def test_register_unicode_font_is_thread_safe(monkeypatch):
    text_module.reset_font_cache()
    register_calls = 0

    class DummyFont:
        def __init__(self, name: str, path: str) -> None:
            self.name = name
            self.path = path

    registered: set[str] = set()

    def fake_register(font_obj: DummyFont) -> None:
        nonlocal register_calls
        register_calls += 1
        registered.add(font_obj.name)

    monkeypatch.setattr(
        text_module, "_UNICODE_CANDIDATES", ("/virtual/unicode-thread-test.ttf",)
    )
    monkeypatch.setattr(text_module.os.path, "exists", lambda _p: True)
    monkeypatch.setattr(text_module, "TTFont", DummyFont)
    monkeypatch.setattr(pdfmetrics, "registerFont", fake_register)
    monkeypatch.setattr(pdfmetrics, "getRegisteredFontNames", lambda: list(registered))

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(lambda _: text_module.register_unicode_font(), range(16))
        )

    assert all(r == text_module._UNICODE_FONT_NAME for r in results)
    assert register_calls == 1
    text_module.reset_font_cache()
