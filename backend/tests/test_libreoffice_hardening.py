"""Unit tests for LibreOffice CLI hardening, process killing, rlimits, and cleanup."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from converters import office as office_module


def _patch_mkdtemp(monkeypatch, temp_root: Path) -> list[Path]:
    temp_root.mkdir(parents=True, exist_ok=True)
    created: list[Path] = []
    real_mkdtemp = tempfile.mkdtemp

    def _wrapped(suffix=None, prefix=None, dir=None):
        del dir
        path = Path(real_mkdtemp(suffix=suffix, prefix=prefix, dir=str(temp_root)))
        created.append(path)
        return str(path)

    monkeypatch.setattr(office_module.tempfile, "mkdtemp", _wrapped)
    return created


def test_libreoffice_flags_and_unique_profiles_per_call(monkeypatch, tmp_path):
    temp_root = tmp_path / "lo_runs"
    created = _patch_mkdtemp(monkeypatch, temp_root)
    captured_cmds: list[list[str]] = []

    class FakeProc:
        def __init__(self, cmd, **_kwargs):
            self.pid = 4242
            self.returncode = 0
            self.stdout = None
            self.stderr = None
            captured_cmds.append(list(cmd))
            outdir = cmd[cmd.index("--outdir") + 1]
            (Path(outdir) / "input.pdf").write_bytes(b"%PDF-1.4\n%%EOF")

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            del timeout
            return ("", "")

    monkeypatch.setattr(office_module.subprocess, "Popen", FakeProc)

    first = office_module.convert_with_libreoffice(b"doc1", "docx", "pdf")
    second = office_module.convert_with_libreoffice(b"doc2", "docx", "pdf")

    assert first.getvalue().startswith(b"%PDF-")
    assert second.getvalue().startswith(b"%PDF-")
    assert len(captured_cmds) == 2

    profiles = []
    for cmd in captured_cmds:
        for flag in (
            "--headless",
            "--norestore",
            "--nolockcheck",
            "--nodefault",
            "--nologo",
            "--nofirststartwizard",
        ):
            assert flag in cmd
        prof_arg = next(a for a in cmd if a.startswith("-env:UserInstallation="))
        profiles.append(prof_arg)

    assert profiles[0] != profiles[1]
    assert len(created) == 2
    assert list(temp_root.iterdir()) == []


def test_no_temp_dir_leak_on_failure_and_timeout(monkeypatch, tmp_path):
    temp_root = tmp_path / "lo_leaks"
    created = _patch_mkdtemp(monkeypatch, temp_root)

    class FailingProc:
        def __init__(self, _cmd, **_kwargs):
            self.pid = 1001
            self.returncode = 1
            self.stdout = None
            self.stderr = None

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            del timeout
            return ("", "secret_filename.docx internal failure")

    monkeypatch.setattr(office_module.subprocess, "Popen", FailingProc)
    with pytest.raises(RuntimeError) as fail_exc:
        office_module.convert_with_libreoffice(b"bad", "docx", "pdf")
    assert "secret_filename" not in str(fail_exc.value)
    assert "internal failure" not in str(fail_exc.value)
    assert len(created) == 1
    assert list(temp_root.iterdir()) == []

    killed: list[int] = []

    class HangingProc:
        def __init__(self, _cmd, **_kwargs):
            self.pid = 2002
            self.returncode = None
            self.stdout = None
            self.stderr = None
            self.calls = 0

        def poll(self):
            return self.returncode

        def communicate(self, timeout=None):
            self.calls += 1
            if self.calls == 1:
                raise subprocess.TimeoutExpired(cmd="soffice", timeout=timeout or 1)
            self.returncode = -9
            return ("", "")

        def kill(self):
            killed.append(self.pid)
            self.returncode = -9

    monkeypatch.setattr(office_module.subprocess, "Popen", HangingProc)
    monkeypatch.setattr(
        office_module, "_kill_process_group", lambda p: killed.append(p.pid)
    )
    with pytest.raises(office_module.ConversionTimeoutError):
        office_module.convert_with_libreoffice(b"slow", "pptx", "pdf", timeout=1)
    assert killed == [2002]
    assert len(created) == 2
    assert list(temp_root.iterdir()) == []


def test_real_subprocess_timeout_cleans_temp_dir(monkeypatch, tmp_path):
    temp_root = tmp_path / "lo_real_timeout"
    created = _patch_mkdtemp(monkeypatch, temp_root)
    real_popen = subprocess.Popen

    def _spawn_sleeper(_cmd, **kwargs):
        return real_popen(
            [sys.executable, "-c", "import time; time.sleep(30)"], **kwargs
        )

    monkeypatch.setattr(office_module.subprocess, "Popen", _spawn_sleeper)
    with pytest.raises(office_module.ConversionTimeoutError):
        office_module.convert_with_libreoffice(b"slow", "docx", "pdf", timeout=0.3)

    assert len(created) == 1
    assert list(temp_root.iterdir()) == []


def test_kill_process_group_uses_killpg_on_posix(monkeypatch):
    killpg_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(office_module.os, "name", "posix")
    monkeypatch.setattr(
        office_module.os,
        "killpg",
        lambda pid, sig: killpg_calls.append((pid, sig)),
        raising=False,
    )
    monkeypatch.setattr(office_module.signal, "SIGKILL", 9, raising=False)

    proc = SimpleNamespace(pid=777, poll=lambda: None, kill=lambda: None)
    office_module._kill_process_group(proc)
    assert killpg_calls == [(777, 9)]

    # Swallows ProcessLookupError if process already exited.
    def _missing(_pid, _sig):
        raise ProcessLookupError

    monkeypatch.setattr(office_module.os, "killpg", _missing, raising=False)
    office_module._kill_process_group(proc)


def test_kill_process_group_falls_back_to_kill_on_non_posix(monkeypatch):
    killed: list[bool] = []
    monkeypatch.setattr(office_module.os, "name", "nt")
    proc = SimpleNamespace(pid=888, poll=lambda: None, kill=lambda: killed.append(True))
    office_module._kill_process_group(proc)
    assert killed == [True]
    assert os.name in ("nt", "posix")


def test_resource_limits_applied_and_capped(monkeypatch):
    del monkeypatch
    applied: list[tuple[int, tuple[int, int]]] = []
    fake_res = SimpleNamespace(
        RLIMIT_CPU=0,
        RLIMIT_AS=9,
        RLIM_INFINITY=-1,
        getrlimit=lambda which: (-1, 60) if which == 0 else (-1, -1),
        setrlimit=lambda which, vals: applied.append((which, vals)),
    )

    preexec = office_module._build_preexec_fn(90, 512, res_mod=fake_res)
    assert preexec is not None
    preexec()
    assert (0, (60, 60)) in applied
    assert (9, (512 * 1024 * 1024, 512 * 1024 * 1024)) in applied

    applied.clear()
    preexec_no_mem = office_module._build_preexec_fn(30, 0, res_mod=fake_res)
    assert preexec_no_mem is not None
    preexec_no_mem()
    assert applied == [(0, (30, 60))]
