from io import BytesIO
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import zipfile
from typing import Callable

from docx import Document
from docx.shared import Inches
from PIL import Image
from pptx import Presentation
from pptx.util import Inches as PptxInches
from pdf2docx import Converter as Pdf2DocxConverter
import pypdfium2 as pdfium
from pypdf import PdfReader, PdfWriter
import pytesseract
from reportlab.lib.pagesizes import letter
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

from validators import MAX_PDF_PAGES, ValidationError


class ConversionTimeoutError(TimeoutError):
    """Raised when an external converter process exceeds its timeout."""


def _register_unicode_font() -> str:
    """Register DejaVuSans if available in the container; fallback to Helvetica."""
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            font_name = "AppUnicode"
            if font_name not in pdfmetrics.getRegisteredFontNames():
                pdfmetrics.registerFont(TTFont(font_name, path))
            return font_name
    return "Helvetica"


def text_to_pdf(text: str) -> BytesIO:
    """Render plain text into a paginated PDF using a Unicode-capable font."""
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    _, height = letter
    font_name = _register_unicode_font()
    c.setFont(font_name, 10)
    y = height - 50

    for line in text.expandtabs(4).splitlines():
        wrapped = textwrap.wrap(line, width=88, break_long_words=True) or [""]
        for wline in wrapped:
            if y < 50:
                c.showPage()
                c.setFont(font_name, 10)
                y = height - 50
            c.drawString(50, y, wline)
            y -= 15

    c.save()
    buf.seek(0)
    return buf


def convert_with_libreoffice(
    file_bytes: bytes, source_ext: str, target_ext: str, timeout: int = 90
) -> BytesIO:
    """Convert Office documents via headless LibreOffice with an isolated user profile."""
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
                timeout=timeout,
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


def render_pdf_pages(pdf_bytes: bytes, scale: float = 2.0) -> list[Image.Image]:
    """Render PDF pages to PIL Images, enforcing the page cap."""
    pdf = pdfium.PdfDocument(pdf_bytes)
    try:
        page_count = len(pdf)
        if page_count > MAX_PDF_PAGES:
            raise ValidationError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit.")
        return [pdf[i].render(scale=scale).to_pil() for i in range(page_count)]
    finally:
        pdf.close()


def pack_images(
    images: list[Image.Image], base_name: str, target: str
) -> tuple[bytes, str, str]:
    """Return a single image or a ZIP archive of page images."""
    fmt = "JPEG" if target == "jpeg" else "PNG"
    mime = "image/jpeg" if target == "jpeg" else "image/png"

    if len(images) == 1:
        img = images[0].convert("RGB") if fmt == "JPEG" else images[0]
        buf = BytesIO()
        img.save(buf, format=fmt)
        return buf.getvalue(), f"{base_name}.{target}", mime

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, img in enumerate(images, 1):
            out_img = img.convert("RGB") if fmt == "JPEG" else img
            img_buf = BytesIO()
            out_img.save(img_buf, format=fmt)
            zf.writestr(f"{base_name}_page_{idx}.{target}", img_buf.getvalue())
    return zip_buf.getvalue(), f"{base_name}_{target}s.zip", "application/zip"


def images_to_docx(images: list[Image.Image]) -> bytes:
    """Embed images into a DOCX document, scaling to fit page width."""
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


def pdf_to_docx(pdf_bytes: bytes) -> bytes:
    """Convert PDF to DOCX using pdf2docx, falling back to page images."""
    try:
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = os.path.join(tmpdir, "input.pdf")
            docx_path = os.path.join(tmpdir, "output.docx")
            with open(pdf_path, "wb") as f:
                f.write(pdf_bytes)

            cv = Pdf2DocxConverter(pdf_path)
            cv.convert(docx_path)
            cv.close()

            with open(docx_path, "rb") as f:
                return f.read()
    except Exception:
        return images_to_docx(render_pdf_pages(pdf_bytes, scale=2.0))


def extract_text(file_bytes: bytes, ext: str) -> str:
    """Extract text from TXT, PDF (with OCR fallback), DOCX (including tables), PPTX, or images."""
    stream = BytesIO(file_bytes)
    if ext == "txt":
        return file_bytes.decode("utf-8", errors="replace")
    if ext in ("png", "jpeg"):
        with Image.open(stream) as img:
            return pytesseract.image_to_string(img)
    if ext == "pdf":
        reader = PdfReader(stream)
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
        if not text:
            images = render_pdf_pages(file_bytes, scale=2.0)
            text = "\n\n".join(pytesseract.image_to_string(img) for img in images)
        return text
    if ext == "docx":
        doc = Document(stream)
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
                if cells:
                    parts.append(" | ".join(cells))
        return "\n".join(parts)
    if ext == "pptx":
        prs = Presentation(stream)
        parts = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame and shape.text_frame.text.strip():
                    parts.append(shape.text_frame.text.strip())
                elif shape.has_table:
                    for row in shape.table.rows:
                        cells = [c.text.strip() for c in row.cells if c.text.strip()]
                        if cells:
                            parts.append(" | ".join(cells))
        return "\n".join(parts)
    raise ValidationError(f"Unsupported text source format: {ext}")


def text_to_docx(text: str) -> bytes:
    """Write plain text lines into a DOCX document."""
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def text_to_pptx(text: str, max_chars: int = 550) -> bytes:
    """Split text along paragraph/word boundaries into clean slides."""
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


# --- Dispatch Handlers ---

def _img_to_img_or_pdf(file_bytes: bytes, base_name: str, target: str) -> tuple[bytes, str, str]:
    with Image.open(BytesIO(file_bytes)) as img:
        if target in ("jpeg", "pdf") and img.mode in ("RGBA", "P"):
            img = img.convert("RGB")
        buf = BytesIO()
        fmt = "JPEG" if target == "jpeg" else target.upper()
        img.save(buf, format=fmt)
    mime = {
        "png": "image/png",
        "jpeg": "image/jpeg",
        "pdf": "application/pdf",
    }[target]
    return buf.getvalue(), f"{base_name}.{target}", mime


def _img_to_docx(file_bytes: bytes, base_name: str, _target: str) -> tuple[bytes, str, str]:
    with Image.open(BytesIO(file_bytes)) as img:
        data = images_to_docx([img.copy()])
    return data, f"{base_name}.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _img_to_pptx(file_bytes: bytes, base_name: str, _target: str) -> tuple[bytes, str, str]:
    with Image.open(BytesIO(file_bytes)) as img:
        data = images_to_pptx([img.copy()])
    return data, f"{base_name}.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"


def _to_pdf_bytes(file_bytes: bytes, source: str) -> bytes:
    """Normalize any supported format into PDF bytes (used by converters and cross-format merge)."""
    if source == "pdf":
        return file_bytes
    if source in ("png", "jpeg"):
        data, _, _ = _img_to_img_or_pdf(file_bytes, "tmp", "pdf")
        return data
    if source in ("docx", "pptx"):
        return convert_with_libreoffice(file_bytes, source, "pdf").getvalue()
    if source == "txt":
        return text_to_pdf(file_bytes.decode("utf-8", errors="replace")).getvalue()
    raise ValidationError(f"Cannot normalize {source} to PDF.")


def _doc_to_images(source: str) -> Callable[[bytes, str, str], tuple[bytes, str, str]]:
    def handler(file_bytes: bytes, base_name: str, target: str) -> tuple[bytes, str, str]:
        pdf_bytes = _to_pdf_bytes(file_bytes, source)
        images = render_pdf_pages(pdf_bytes, scale=2.0)
        return pack_images(images, base_name, target)
    return handler


def _text_based(source: str, target: str) -> Callable[[bytes, str, str], tuple[bytes, str, str]]:
    def handler(file_bytes: bytes, base_name: str, _target: str) -> tuple[bytes, str, str]:
        text = extract_text(file_bytes, source)
        if target == "txt":
            return text.encode("utf-8"), f"{base_name}.txt", "text/plain; charset=utf-8"
        if target == "pdf":
            return text_to_pdf(text).getvalue(), f"{base_name}.pdf", "application/pdf"
        if target == "docx":
            return text_to_docx(text), f"{base_name}.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if target == "pptx":
            return text_to_pptx(text), f"{base_name}.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"
        raise ValidationError(f"Unsupported target: {target}")
    return handler


DISPATCH_TABLE: dict[tuple[str, str], Callable[[bytes, str, str], tuple[bytes, str, str]]] = {
    # Image -> Any
    ("png", "png"): _img_to_img_or_pdf,
    ("png", "jpeg"): _img_to_img_or_pdf,
    ("png", "pdf"): _img_to_img_or_pdf,
    ("png", "docx"): _img_to_docx,
    ("png", "pptx"): _img_to_pptx,
    ("png", "txt"): _text_based("png", "txt"),
    ("jpeg", "png"): _img_to_img_or_pdf,
    ("jpeg", "jpeg"): _img_to_img_or_pdf,
    ("jpeg", "pdf"): _img_to_img_or_pdf,
    ("jpeg", "docx"): _img_to_docx,
    ("jpeg", "pptx"): _img_to_pptx,
    ("jpeg", "txt"): _text_based("jpeg", "txt"),
    # Office -> PDF (high-fidelity LibreOffice)
    ("docx", "pdf"): lambda b, name, t: (
        convert_with_libreoffice(b, "docx", "pdf").getvalue(),
        f"{name}.pdf",
        "application/pdf",
    ),
    ("pptx", "pdf"): lambda b, name, t: (
        convert_with_libreoffice(b, "pptx", "pdf").getvalue(),
        f"{name}.pdf",
        "application/pdf",
    ),
    # PDF -> DOCX / PPTX
    ("pdf", "docx"): lambda b, name, t: (
        pdf_to_docx(b),
        f"{name}.docx",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
    ("pdf", "pptx"): lambda b, name, t: (
        images_to_pptx(render_pdf_pages(b, scale=2.0)),
        f"{name}.pptx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ),
    # Document -> Images
    ("pdf", "png"): _doc_to_images("pdf"),
    ("pdf", "jpeg"): _doc_to_images("pdf"),
    ("docx", "png"): _doc_to_images("docx"),
    ("docx", "jpeg"): _doc_to_images("docx"),
    ("pptx", "png"): _doc_to_images("pptx"),
    ("pptx", "jpeg"): _doc_to_images("pptx"),
    ("txt", "png"): _doc_to_images("txt"),
    ("txt", "jpeg"): _doc_to_images("txt"),
    # Remaining Document -> Document
    ("txt", "txt"): _text_based("txt", "txt"),
    ("txt", "pdf"): _text_based("txt", "pdf"),
    ("txt", "docx"): _text_based("txt", "docx"),
    ("txt", "pptx"): _text_based("txt", "pptx"),
    ("pdf", "txt"): _text_based("pdf", "txt"),
    ("pdf", "pdf"): lambda b, name, t: (b, f"{name}.pdf", "application/pdf"),
    ("docx", "txt"): _text_based("docx", "txt"),
    ("docx", "docx"): lambda b, name, t: (b, f"{name}.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("docx", "pptx"): _text_based("docx", "pptx"),
    ("pptx", "txt"): _text_based("pptx", "txt"),
    ("pptx", "docx"): _text_based("pptx", "docx"),
    ("pptx", "pptx"): lambda b, name, t: (b, f"{name}.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
}


def convert_file(
    file_bytes: bytes, source: str, target: str, base_name: str
) -> tuple[bytes, str, str]:
    """Convert a single validated file using the dispatch table."""
    handler = DISPATCH_TABLE.get((source, target))
    if not handler:
        raise ValidationError(f"Conversion from {source} to {target} is not supported.")
    return handler(file_bytes, base_name, target)


def merge_files(
    items: list[tuple[bytes, str, str]], target: str
) -> tuple[bytes, str, str]:
    """Merge multiple files (even of different formats) into one output file."""
    if target == "pdf":
        writer = PdfWriter()
        total_pages = 0
        for file_bytes, source, _ in items:
            pdf_bytes = _to_pdf_bytes(file_bytes, source)
            reader = PdfReader(BytesIO(pdf_bytes))
            total_pages += len(reader.pages)
            if total_pages > MAX_PDF_PAGES:
                raise ValidationError(
                    f"Merged PDF exceeds the {MAX_PDF_PAGES}-page limit."
                )
            for page in reader.pages:
                writer.add_page(page)
        buf = BytesIO()
        writer.write(buf)
        return buf.getvalue(), "merged.pdf", "application/pdf"

    if target in ("txt", "docx", "pptx"):
        sections = []
        for file_bytes, source, name in items:
            extracted = extract_text(file_bytes, source).strip()
            sections.append(f"--- {name} ---\n{extracted}")
        combined = "\n\n".join(sections)
        if target == "txt":
            return combined.encode("utf-8"), "merged.txt", "text/plain; charset=utf-8"
        if target == "docx":
            return text_to_docx(combined), "merged.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        return text_to_pptx(combined), "merged.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"

    if target in ("png", "jpeg"):
        all_images: list[Image.Image] = []
        for file_bytes, source, _ in items:
            if source in ("png", "jpeg"):
                with Image.open(BytesIO(file_bytes)) as img:
                    all_images.append(img.copy())
            else:
                pdf_bytes = _to_pdf_bytes(file_bytes, source)
                all_images.extend(render_pdf_pages(pdf_bytes, scale=2.0))
            if len(all_images) > MAX_PDF_PAGES:
                raise ValidationError(
                    f"Merged image count exceeds the {MAX_PDF_PAGES}-page limit."
                )
        return pack_images(all_images, "merged", target)

    raise ValidationError(f"Unsupported merge target format: {target}")