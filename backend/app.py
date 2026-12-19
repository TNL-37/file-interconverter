from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
from io import BytesIO
from PIL import Image
from pypdf import PdfReader
from docx import Document
from docx.shared import Inches
from pptx import Presentation
from pptx.util import Inches as PptxInches
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
import pypdfium2 as pdfium
from pdf2docx import Converter as Pdf2DocxConverter
import pytesseract
import textwrap
import subprocess
import tempfile
import zipfile
import os

app = Flask(__name__)
CORS(app)

def text_to_pdf(text: str) -> BytesIO:
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=letter)
    width, height = letter
    y = height - 50
    for line in text.splitlines():
        wrapped = textwrap.wrap(line, width=90) or [""]
        for wline in wrapped:
            if y < 50:
                c.showPage()
                y = height - 50
            c.drawString(50, y, wline)
            y -= 15
    c.save()
    buf.seek(0)
    return buf

def convert_with_libreoffice(file_bytes: bytes, source_ext: str, target_ext: str) -> BytesIO:
    with tempfile.TemporaryDirectory() as tmpdir:
        input_path = os.path.join(tmpdir, f"input.{source_ext}")
        with open(input_path, "wb") as out_f:
            out_f.write(file_bytes)

        result = subprocess.run(
            [
                "soffice",
                "--headless",
                "--convert-to",
                target_ext,
                "--outdir",
                tmpdir,
                input_path,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )

        output_path = os.path.join(tmpdir, f"input.{target_ext}")
        if result.returncode != 0 or not os.path.exists(output_path):
            raise RuntimeError(
                f"LibreOffice conversion failed: {result.stderr or result.stdout}"
            )

        with open(output_path, "rb") as in_f:
            buf = BytesIO(in_f.read())
        buf.seek(0)
        return buf

def render_pdf_pages(pdf_bytes: bytes, scale: float = 2.0):
    pdf = pdfium.PdfDocument(pdf_bytes)
    images = []
    for i in range(len(pdf)):
        page = pdf[i]
        images.append(page.render(scale=scale).to_pil())
    pdf.close()
    return images

def send_images_response(images, base_name: str, target: str):
    fmt = "JPEG" if target == "jpeg" else "PNG"
    if len(images) == 1:
        img = images[0].convert("RGB") if fmt == "JPEG" else images[0]
        buf = BytesIO()
        img.save(buf, format=fmt)
        buf.seek(0)
        return send_file(buf, as_attachment=True, download_name=f"{base_name}.{target}")

    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, img in enumerate(images, 1):
            if fmt == "JPEG":
                img = img.convert("RGB")
            img_buf = BytesIO()
            img.save(img_buf, format=fmt)
            zf.writestr(f"{base_name}_page_{idx}.{target}", img_buf.getvalue())
    zip_buf.seek(0)
    return send_file(
        zip_buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"{base_name}_{target}s.zip",
    )

def images_to_docx(images) -> BytesIO:
    doc = Document()
    for img in images:
        img_buf = BytesIO()
        img.save(img_buf, format="PNG")
        img_buf.seek(0)
        doc.add_picture(img_buf, width=Inches(6.5))
    buf = BytesIO()
    doc.save(buf)
    buf.seek(0)
    return buf

def images_to_pptx(images) -> BytesIO:
    prs = Presentation()
    if images:
        w, h = images[0].size
        prs.slide_width = PptxInches(10)
        prs.slide_height = PptxInches(10 * (h / w))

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
    buf.seek(0)
    return buf

def pdf_to_docx(pdf_bytes: bytes) -> BytesIO:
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
                buf = BytesIO(f.read())
            buf.seek(0)
            return buf
    except Exception:
        return images_to_docx(render_pdf_pages(pdf_bytes, scale=2.0))

def extract_text(file_bytes: bytes, ext: str) -> str:
    stream = BytesIO(file_bytes)
    if ext == "txt":
        return file_bytes.decode("utf-8", errors="replace")
    elif ext == "pdf":
        reader = PdfReader(stream)
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
        if not text:
            # OCR fallback for image-only PDFs
            images = render_pdf_pages(file_bytes, scale=2.0)
            text = "\n\n".join(pytesseract.image_to_string(img) for img in images)
        return text
    elif ext == "docx":
        doc = Document(stream)
        return "\n".join(p.text for p in doc.paragraphs)
    elif ext == "pptx":
        prs = Presentation(stream)
        lines = []
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    lines.append(shape.text_frame.text)
        return "\n".join(lines)
    raise ValueError(f"Unsupported text source format: {ext}")

@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"})

@app.route("/convert", methods=["POST"])
def convert():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    f = request.files["file"]
    target = request.form.get("target_format", "").lower().strip()
    if not f.filename or "." not in f.filename:
        return jsonify({"error": "Invalid filename"}), 400

    source = f.filename.rsplit(".", 1)[1].lower()
    if source == "jpg":
        source = "jpeg"
    if target == "jpg":
        target = "jpeg"

    base_name = f.filename.rsplit(".", 1)[0]
    file_bytes = f.read()

    try:
        # 1. Image -> ANY format
        if source in ("png", "jpeg"):
            img = Image.open(BytesIO(file_bytes))
            if target in ("png", "jpeg", "pdf"):
                if target in ("jpeg", "pdf") and img.mode in ("RGBA", "P"):
                    img = img.convert("RGB")
                buf = BytesIO()
                fmt = "JPEG" if target == "jpeg" else target.upper()
                img.save(buf, format=fmt)
                buf.seek(0)
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.{target}")
            elif target == "docx":
                buf = images_to_docx([img])
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.docx")
            elif target == "pptx":
                buf = images_to_pptx([img])
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.pptx")
            elif target == "txt":
                text = pytesseract.image_to_string(img)
                buf = BytesIO(text.encode("utf-8"))
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.txt")

        # 2. High-fidelity DOCX / PPTX -> PDF
        if source in ("docx", "pptx") and target == "pdf":
            buf = convert_with_libreoffice(file_bytes, source, "pdf")
            return send_file(buf, as_attachment=True, download_name=f"{base_name}.pdf")

        # 3. Document (PDF / DOCX / PPTX / TXT) -> PNG / JPEG
        if source in ("pdf", "docx", "pptx", "txt") and target in ("png", "jpeg"):
            if source == "pdf":
                pdf_bytes = file_bytes
            elif source in ("docx", "pptx"):
                pdf_bytes = convert_with_libreoffice(file_bytes, source, "pdf").getvalue()
            else:
                text = file_bytes.decode("utf-8", errors="replace")
                pdf_bytes = text_to_pdf(text).getvalue()
            images = render_pdf_pages(pdf_bytes, scale=2.0)
            return send_images_response(images, base_name, target)

        # 4. High-fidelity PDF -> DOCX / PPTX
        if source == "pdf" and target == "docx":
            buf = pdf_to_docx(file_bytes)
            return send_file(buf, as_attachment=True, download_name=f"{base_name}.docx")
        if source == "pdf" and target == "pptx":
            buf = images_to_pptx(render_pdf_pages(file_bytes, scale=2.0))
            return send_file(buf, as_attachment=True, download_name=f"{base_name}.pptx")

        # 5. Remaining Document -> Document conversions
        if source in ("txt", "pdf", "docx", "pptx"):
            text = extract_text(file_bytes, source)
            if target == "txt":
                buf = BytesIO(text.encode("utf-8"))
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.txt")
            elif target == "pdf":
                buf = text_to_pdf(text)
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.pdf")
            elif target == "docx":
                doc = Document()
                for line in text.splitlines():
                    doc.add_paragraph(line)
                buf = BytesIO()
                doc.save(buf)
                buf.seek(0)
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.docx")
            elif target == "pptx":
                prs = Presentation()
                layout = prs.slide_layouts[1]
                chunks = [text[i:i+600] for i in range(0, max(len(text), 1), 600)]
                for idx, chunk in enumerate(chunks, 1):
                    slide = prs.slides.add_slide(layout)
                    slide.shapes.title.text = f"Slide {idx}"
                    slide.placeholders[1].text = chunk
                buf = BytesIO()
                prs.save(buf)
                buf.seek(0)
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.pptx")

        return jsonify({"error": f"Conversion from {source} to {target} not supported"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == "__main__":
    app.run(debug=True, port=5000)