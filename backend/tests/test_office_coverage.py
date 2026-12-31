"""Unit tests covering edge-case branches in converters.office."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path
import subprocess
from types import SimpleNamespace

from pptx import Presentation
import pytest

from converters import office

pytestmark = pytest.mark.unit


class _FailingResource:
    RLIM_INFINITY = -1
    RLIMIT_CPU = 1
    RLIMIT_AS = 2

    def getrlimit(self, _const: int) -> tuple[int, int]:
        return (10, -1)

    def setrlimit(self, const: int, _limits: tuple[int, int]) -> None:
        if const == self.RLIMIT_CPU:
            raise OSError("cpu rlimit unsupported")
        raise ValueError("as rlimit unsupported")


def test_acquire_slot_respects_expired_and_clamped_budget(monkeypatch):
    monkeypatch.setattr(office, "remaining_budget_seconds", lambda: 0.0)
    with pytest.raises(office.ConversionTimeoutError):
        with office.acquire_libreoffice_slot():
            pass

    sem = office.get_libreoffice_semaphore()
    assert sem.acquire(blocking=False)
    try:
        monkeypatch.setattr(office, "remaining_budget_seconds", lambda: 0.05)
        with pytest.raises(office.ServiceBusyError):
            with office.acquire_libreoffice_slot(acquire_timeout=5.0, retry_after=3):
                pass
    finally:
        sem.release()


def test_build_preexec_fn_none_and_rlimit_errors(monkeypatch):
    monkeypatch.setattr(office, "_resource_mod", None)
    assert office._build_preexec_fn(10, 256) is None

    fn = office._build_preexec_fn(10, 256, res_mod=_FailingResource())
    assert fn is not None
    fn()


def test_kill_process_group_fallbacks(monkeypatch):
    killed = {"called": False}

    def _boom_killpg(_pid: int, _sig: int) -> None:
        raise OSError("no killpg")

    class _FakeProc:
        pid = 12345

        def poll(self):
            return None

        def kill(self) -> None:
            killed["called"] = True
            raise OSError("already gone")

    fake_os = SimpleNamespace(name="posix", killpg=_boom_killpg)
    fake_sig = SimpleNamespace(SIGKILL=9)
    monkeypatch.setattr(office, "os", fake_os)
    monkeypatch.setattr(office, "signal", fake_sig)
    office._kill_process_group(_FakeProc())  # type: ignore[arg-type]
    assert killed["called"] is True


def test_drain_after_kill_timeout_and_generic_error():
    closed = {"count": 0}

    class _BadStream:
        def close(self) -> None:
            closed["count"] += 1
            raise OSError("close failed")

    class _HungProc:
        stdout = _BadStream()
        stderr = _BadStream()

        def communicate(self, timeout: int = 5):
            raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout)

        def wait(self, timeout: int = 2):
            raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout)

    office._drain_after_kill(_HungProc())  # type: ignore[arg-type]
    assert closed["count"] == 2

    class _ErrorProc:
        def communicate(self, timeout: int = 5):
            raise RuntimeError("pipe broken")

    office._drain_after_kill(_ErrorProc())  # type: ignore[arg-type]


def test_convert_with_libreoffice_budget_and_posix_paths(monkeypatch):
    import os as real_os

    monkeypatch.setattr(office, "remaining_budget_seconds", lambda: 0.0)
    with pytest.raises(office.ConversionTimeoutError):
        office.convert_with_libreoffice(b"docx", "docx", "pdf")

    monkeypatch.setattr(office, "remaining_budget_seconds", lambda: 15.0)
    captured: dict[str, object] = {}

    class _FakePath:
        def __init__(self, value: str) -> None:
            self._value = value

        def as_uri(self) -> str:
            return "file:///tmp/fi_profile"

    class _FakeProc:
        pid = 42
        returncode = 0
        stdout = None
        stderr = None

        def __init__(self, cmd: list[str], **kwargs) -> None:
            captured.update(kwargs)
            self._out = Path(kwargs["cwd"]) / "input.pdf"

        def poll(self):
            return 0

        def communicate(self, timeout: float = 10):
            self._out.write_bytes(b"%PDF-1.4\n%%EOF")
            return ("", "")

    fake_os = SimpleNamespace(
        name="posix",
        path=real_os.path,
        makedirs=real_os.makedirs,
        killpg=lambda _pid, _sig: None,
    )
    monkeypatch.setattr(office, "os", fake_os)
    monkeypatch.setattr(office, "Path", _FakePath)
    monkeypatch.setattr(office, "_build_preexec_fn", lambda *_a, **_kw: lambda: None)
    monkeypatch.setattr(office.subprocess, "Popen", _FakeProc)

    result = office.convert_with_libreoffice(b"docx", "docx", "pdf", timeout=30)
    assert result.getvalue().startswith(b"%PDF-1.4")
    assert captured.get("start_new_session") is True
    assert callable(captured.get("preexec_fn"))

    killed = {"count": 0}

    class _CrashProc:
        pid = 99
        returncode = None
        stdout = None
        stderr = None

        def __init__(self, _cmd: list[str], **_kwargs) -> None:
            pass

        def poll(self):
            return None

        def communicate(self, timeout: float = 10):
            raise RuntimeError("unexpected subprocess error")

        def kill(self) -> None:
            killed["count"] += 1

    monkeypatch.setattr(
        office,
        "os",
        SimpleNamespace(
            name="posix",
            path=real_os.path,
            makedirs=real_os.makedirs,
            killpg=lambda _pid, _sig: killed.__setitem__("count", killed["count"] + 1),
        ),
    )
    monkeypatch.setattr(office.subprocess, "Popen", _CrashProc)
    monkeypatch.setattr(office, "_drain_after_kill", lambda _proc: None)
    with pytest.raises(RuntimeError, match="unexpected subprocess error"):
        office.convert_with_libreoffice(b"docx", "docx", "pdf", timeout=30)
    assert killed["count"] == 1


def test_text_to_pptx_flushes_slides_on_long_and_overflow_paragraphs():
    long_para = " ".join(["word"] * 12)
    pptx_long = office.text_to_pptx(f"Intro line\n{long_para}", max_chars=30)
    prs_long = Presentation(BytesIO(pptx_long))
    assert len(prs_long.slides) >= 3

    pptx_wrap = office.text_to_pptx("First short\nSecond short", max_chars=18)
    prs_wrap = Presentation(BytesIO(pptx_wrap))
    assert len(prs_wrap.slides) == 2
