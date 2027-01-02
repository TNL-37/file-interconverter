"""Office document converters (hardened LibreOffice headless, DOCX, and PPTX)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from io import BytesIO
import math
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tempfile
import textwrap
import threading
import time
from typing import Any
import uuid

from docx import Document
from docx.shared import Emu, Inches
from PIL import Image
from pptx import Presentation
from pptx.util import Emu as PptxEmu, Inches as PptxInches

from config import settings
from validators import ValidationError

try:
    import resource as _resource_mod
except ImportError:  # pragma: no cover - Windows does not ship resource
    _resource_mod = None

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"

_active_deadline: ContextVar[float | None] = ContextVar(
    "active_conversion_deadline", default=None
)
_libreoffice_semaphore = threading.BoundedSemaphore(settings.max_concurrent_libreoffice)


class ConversionTimeoutError(TimeoutError):
    """Raised when a conversion operation exceeds its time budget."""


class ServiceBusyError(RuntimeError):
    """Raised when LibreOffice concurrency slots are saturated."""

    def __init__(self, message: str, retry_after: int = 10) -> None:
        super().__init__(message)
        self.retry_after = max(1, retry_after)


@contextmanager
def conversion_deadline(deadline: float | None) -> Iterator[None]:
    """Bind a monotonic deadline to the current execution context."""
    token = _active_deadline.set(deadline)
    try:
        yield
    finally:
        _active_deadline.reset(token)


def remaining_budget_seconds(deadline: float | None = None) -> float | None:
    """Return seconds remaining until the active deadline, or None if unbounded."""
    effective = deadline if deadline is not None else _active_deadline.get()
    if effective is None:
        return None
    return max(0.0, effective - time.monotonic())


def check_deadline(
    message: str = "Operation exceeded time budget.",
    deadline: float | None = None,
) -> None:
    """Raise ConversionTimeoutError if the active deadline has elapsed."""
    remaining = remaining_budget_seconds(deadline)
    if remaining is not None and remaining <= 0.0:
        raise ConversionTimeoutError(message)


def get_libreoffice_semaphore() -> threading.BoundedSemaphore:
    """Return the process-wide semaphore limiting concurrent LibreOffice runs."""
    return _libreoffice_semaphore


@contextmanager
def acquire_libreoffice_slot(
    acquire_timeout: float | None = None,
    retry_after: int | None = None,
) -> Iterator[None]:
    """Acquire a LibreOffice concurrency slot or raise ServiceBusyError."""
    wait_sec = (
        acquire_timeout
        if acquire_timeout is not None
        else settings.libreoffice_acquire_timeout_sec
    )
    remaining = remaining_budget_seconds()
    if remaining is not None:
        if remaining <= 0.0:
            raise ConversionTimeoutError(
                "Document conversion timed out before starting."
            )
        wait_sec = min(wait_sec, remaining)

    retry_delay = (
        retry_after if retry_after is not None else settings.libreoffice_retry_after_sec
    )
    acquired = _libreoffice_semaphore.acquire(timeout=max(0.0, wait_sec))
    if not acquired:
        raise ServiceBusyError(
            "Conversion service is busy. Please retry shortly.",
            retry_after=retry_delay,
        )
    try:
        yield
    finally:
        _libreoffice_semaphore.release()


def _set_rlimit_capped(res_mod: Any, limit_const: int, target: int) -> None:
    """Apply a POSIX resource limit without attempting to raise the hard cap."""
    _, hard = res_mod.getrlimit(limit_const)
    if hard == res_mod.RLIM_INFINITY:
        res_mod.setrlimit(limit_const, (target, target))
    else:
        capped = min(target, hard)
        res_mod.setrlimit(limit_const, (capped, hard))


def _build_preexec_fn(
    cpu_limit_sec: int,
    memory_limit_mb: int,
    res_mod: Any | None = None,
) -> Callable[[], None] | None:
    """Build a POSIX preexec_fn that applies CPU and address-space limits."""
    mod = res_mod if res_mod is not None else _resource_mod
    if mod is None:
        return None
    cpu_cap = max(1, int(cpu_limit_sec))
    mem_bytes = max(0, int(memory_limit_mb)) * 1024 * 1024

    def _apply_limits() -> None:
        try:
            _set_rlimit_capped(mod, mod.RLIMIT_CPU, cpu_cap)
        except (OSError, ValueError):
            pass
        if mem_bytes > 0 and hasattr(mod, "RLIMIT_AS"):
            try:
                _set_rlimit_capped(mod, mod.RLIMIT_AS, mem_bytes)
            except (OSError, ValueError):
                pass

    return _apply_limits


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    """Terminate the spawned subprocess and its process group when supported."""
    if proc.poll() is not None:
        return
    if os.name == "posix" and hasattr(os, "killpg") and hasattr(signal, "SIGKILL"):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _drain_after_kill(proc: subprocess.Popen[str]) -> None:
    """Reap a terminated subprocess and close pipes without blocking indefinitely."""
    try:
        proc.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
    except Exception:
        pass


def _build_libreoffice_command(
    input_path: str,
    outdir: str,
    profile_uri: str,
    target_ext: str,
) -> list[str]:
    """Assemble hardened headless LibreOffice CLI arguments."""
    return [
        "soffice",
        f"-env:UserInstallation={profile_uri}",
        "--headless",
        "--norestore",
        "--nolockcheck",
        "--nodefault",
        "--nologo",
        "--nofirststartwizard",
        "--convert-to",
        target_ext,
        "--outdir",
        outdir,
        input_path,
    ]


def convert_with_libreoffice(
    file_bytes: bytes,
    source_ext: str,
    target_ext: str,
    timeout: int | None = None,
) -> BytesIO:
    """Convert Office documents via hardened headless LibreOffice."""
    effective_timeout = float(
        timeout if timeout is not None else settings.libreoffice_timeout_sec
    )
    with acquire_libreoffice_slot():
        remaining = remaining_budget_seconds()
        if remaining is not None:
            if remaining <= 0.0:
                raise ConversionTimeoutError(
                    "Document conversion timed out. Try a smaller file."
                )
            effective_timeout = min(effective_timeout, remaining)

        tmpdir = tempfile.mkdtemp(prefix="fi_lo_")
        proc: subprocess.Popen[str] | None = None
        try:
            input_path = os.path.join(tmpdir, f"input.{source_ext}")
            profile_dir = os.path.join(tmpdir, f"lo_profile_{uuid.uuid4().hex}")
            os.makedirs(profile_dir, exist_ok=True)
            profile_uri = Path(profile_dir).as_uri()

            with open(input_path, "wb") as out_f:
                out_f.write(file_bytes)

            cmd = _build_libreoffice_command(
                input_path, tmpdir, profile_uri, target_ext
            )
            cpu_limit = min(
                settings.libreoffice_cpu_limit_sec,
                max(1, int(math.ceil(effective_timeout))),
            )
            popen_kwargs: dict[str, Any] = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "cwd": tmpdir,
            }
            if os.name == "posix":
                popen_kwargs["start_new_session"] = True
                preexec = _build_preexec_fn(
                    cpu_limit, settings.libreoffice_memory_limit_mb
                )
                if preexec is not None:
                    popen_kwargs["preexec_fn"] = preexec
            elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
                popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

            proc = subprocess.Popen(cmd, **popen_kwargs)
            try:
                proc.communicate(timeout=effective_timeout)
            except subprocess.TimeoutExpired as exc:
                _kill_process_group(proc)
                _drain_after_kill(proc)
                raise ConversionTimeoutError(
                    "Document conversion timed out. Try a smaller file."
                ) from exc
            except BaseException:
                _kill_process_group(proc)
                _drain_after_kill(proc)
                raise

            output_path = os.path.join(tmpdir, f"input.{target_ext}")
            if proc.returncode != 0 or not os.path.exists(output_path):
                raise RuntimeError(f"LibreOffice failed (code {proc.returncode}).")

            with open(output_path, "rb") as in_f:
                buf = BytesIO(in_f.read())
            buf.seek(0)
            return buf
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


def _safe_close_image(img: Any) -> None:
    close_fn = getattr(img, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _save_png_for_office(img: Image.Image, buf: BytesIO) -> None:
    buf.seek(0)
    buf.truncate(0)
    save_img = img
    created_copy = False
    try:
        if img.mode not in ("RGB", "RGBA", "L", "LA", "P", "1"):
            save_img = img.convert("RGB")
            created_copy = True
        save_img.save(buf, format="PNG")
        buf.seek(0)
    finally:
        if created_copy:
            _safe_close_image(save_img)


def images_to_docx_iter(
    images: Iterable[Image.Image],
    *,
    owns_images: bool = False,
) -> bytes:
    """Stream-embed images into a DOCX document within page width and height."""
    doc = Document()
    section = doc.sections[0]
    buffer_emu = int(Inches(0.1))
    max_width = max(
        int(Inches(1.0)),
        int(section.page_width)
        - int(section.left_margin)
        - int(section.right_margin)
        - buffer_emu,
    )
    max_height = max(
        int(Inches(1.0)),
        int(section.page_height)
        - int(section.top_margin)
        - int(section.bottom_margin)
        - buffer_emu,
    )

    img_buf = BytesIO()
    for img in images:
        try:
            check_deadline("DOCX generation timed out. Try fewer pages or fast mode.")
            safe_w = max(1, img.size[0])
            safe_h = max(1, img.size[1])
            scale = min(max_width / safe_w, max_height / safe_h)
            target_w = max(1, int(round(safe_w * scale)))
            target_h = max(1, int(round(safe_h * scale)))

            _save_png_for_office(img, img_buf)
            doc.add_picture(img_buf, width=Emu(target_w), height=Emu(target_h))
        finally:
            if owns_images:
                _safe_close_image(img)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def images_to_docx(images: list[Image.Image]) -> bytes:
    """Embed images into a DOCX document, fitting each within page width and height."""
    return images_to_docx_iter(images, owns_images=False)


def images_to_pptx_iter(
    images: Iterable[Image.Image],
    *,
    owns_images: bool = False,
) -> bytes:
    """Stream-place each image proportionally centered inside the PPTX canvas."""
    prs = Presentation()
    blank_layout = prs.slide_layouts[6]
    slide_w = int(prs.slide_width)
    slide_h = int(prs.slide_height)
    sized = False
    img_buf = BytesIO()

    for img in images:
        try:
            check_deadline("PPTX generation timed out. Try fewer pages or fast mode.")
            safe_w = max(1, img.size[0])
            safe_h = max(1, img.size[1])
            if not sized:
                ratio = max(0.35, min(2.0, safe_h / safe_w))
                prs.slide_width = PptxInches(10)
                prs.slide_height = PptxInches(10 * ratio)
                slide_w = int(prs.slide_width)
                slide_h = int(prs.slide_height)
                sized = True

            slide = prs.slides.add_slide(blank_layout)
            scale = min(slide_w / safe_w, slide_h / safe_h)
            pic_w = max(1, int(round(safe_w * scale)))
            pic_h = max(1, int(round(safe_h * scale)))
            left = (slide_w - pic_w) // 2
            top = (slide_h - pic_h) // 2

            _save_png_for_office(img, img_buf)
            slide.shapes.add_picture(
                img_buf,
                PptxEmu(left),
                PptxEmu(top),
                width=PptxEmu(pic_w),
                height=PptxEmu(pic_h),
            )
        finally:
            if owns_images:
                _safe_close_image(img)

    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def images_to_pptx(images: list[Image.Image]) -> bytes:
    """Place each image proportionally centered inside the PPTX slide canvas."""
    return images_to_pptx_iter(images, owns_images=False)


def text_to_docx(text: str) -> bytes:
    """Write plain text lines into a DOCX document."""
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def text_to_pptx(
    text: str,
    max_chars: int = 550,
    max_slides: int | None = None,
) -> bytes:
    """Split text along paragraph/word boundaries into slides, enforcing slide cap."""
    limit = max_slides if max_slides is not None else settings.max_txt_slides
    prs = Presentation()
    layout = prs.slide_layouts[1]

    paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
    slides_content: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > max_chars:
            for chunk in textwrap.wrap(para, width=max_chars, break_long_words=False):
                if current:
                    slides_content.append(current)
                    current = ""
                slides_content.append(chunk)
        elif current and len(current) + len(para) + 1 > max_chars:
            slides_content.append(current)
            current = para
        else:
            current = f"{current}\n{para}" if current else para

    if current or not slides_content:
        slides_content.append(current)

    if len(slides_content) > limit:
        raise ValidationError(
            f"Text exceeds the maximum limit of {limit} slides.",
            code="VALIDATION_ERROR",
        )

    for idx, content in enumerate(slides_content, 1):
        slide = prs.slides.add_slide(layout)
        first_line = content.splitlines()[0][:50] if content else f"Slide {idx}"
        slide.shapes.title.text = first_line if len(slides_content) > 1 else "Document"
        slide.placeholders[1].text = content

    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()
