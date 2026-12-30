"""Office document converters (LibreOffice headless, DOCX, and PPTX builders)."""

from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap

from docx import Document
from docx.shared import Inches
from PIL import Image
from pptx import Presentation
from pptx.util import Inches as PptxInches

from config import settings

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_PPTX = "application/vnd.openxmlformats-officedocument.presentationml.presentation"


class ConversionTimeoutError(TimeoutError):
    """Raised when an external converter process exceeds its timeout."""


def convert_with_libreoffice(
    file_bytes: bytes,
    source_ext: str,
    target_ext: str,
    timeout: int | None = None,
) -> BytesIO:
    """Convert Office documents via headless LibreOffice with an isolated user profile."""
    effective_timeout = (
        timeout if timeout is not None else settings.libreoffice_timeout_sec
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        input_path = os.path.join(tmpdir, f"input.{source_ext}")
        profile_dir = os.path.join(tmpdir, "lo_profile")
        os.makedirs(profile_dir, exist_ok=True)
        profile_uri = Path(profile_dir).as_uri()

        with open(input_path, "wb") as out_f:
            out_f.write(file_bytes)

        try:
            result = subprocess.run(
                [
                    "soffice",
                    f"-env:UserInstallation={profile_uri}",
                    "--headless",
                    "--nologo",
                    "--nofirststartwizard",
                    "--convert-to",
                    target_ext,
                    "--outdir",
                    tmpdir,
                    input_path,
                ],
                capture_output=True,
                text=True,
                timeout=effective_timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ConversionTimeoutError(
                "Document conversion timed out. Try a smaller file."
            ) from exc

        output_path = os.path.join(tmpdir, f"input.{target_ext}")
        if result.returncode != 0 or not os.path.exists(output_path):
            raise RuntimeError(
                f"LibreOffice failed (code {result.returncode}): "
                f"{result.stderr or result.stdout}"
            )

        with open(output_path, "rb") as in_f:
            buf = BytesIO(in_f.read())
        buf.seek(0)
        return buf


def images_to_docx(images: list[Image.Image]) -> bytes:
    """Embed images into a DOCX document, scaling each image to fit page width."""
    doc = Document()
    max_width = Inches(6.2)
    for img in images:
        img_buf = BytesIO()
        img.save(img_buf, format="PNG")
        img_buf.seek(0)
        doc.add_picture(img_buf, width=max_width)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def images_to_pptx(images: list[Image.Image]) -> bytes:
    """Place each image onto a slide sized to match the first image's aspect ratio."""
    prs = Presentation()
    if images:
        w, h = images[0].size
        ratio = max(0.35, min(2.0, h / max(w, 1)))
        prs.slide_width = PptxInches(10)
        prs.slide_height = PptxInches(10 * ratio)

    blank_layout = prs.slide_layouts[6]
    for img in images:
        slide = prs.slides.add_slide(blank_layout)
        img_buf = BytesIO()
        img.save(img_buf, format="PNG")
        img_buf.seek(0)
        slide.shapes.add_picture(
            img_buf, 0, 0, width=prs.slide_width, height=prs.slide_height
        )

    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()


def text_to_docx(text: str) -> bytes:
    """Write plain text lines into a DOCX document."""
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def text_to_pptx(text: str, max_chars: int = 550) -> bytes:
    """Split text along paragraph/word boundaries into presentation slides."""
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

    for idx, content in enumerate(slides_content, 1):
        slide = prs.slides.add_slide(layout)
        first_line = content.splitlines()[0][:50] if content else f"Slide {idx}"
        slide.shapes.title.text = first_line if len(slides_content) > 1 else "Document"
        slide.placeholders[1].text = content

    buf = BytesIO()
    prs.save(buf)
    return buf.getvalue()
