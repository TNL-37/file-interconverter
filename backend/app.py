from flask import Flask, request, jsonify, send_file
from flask_cors import CORS
from io import BytesIO
from PIL import Image
from pypdf import PdfReader
from docx import Document
from pptx import Presentation
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import letter
import textwrap
import subprocess
import tempfile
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

def convert_with_libreoffice(file_stream, source_ext: str, target_ext: str) -> BytesIO:
    with tempfile.TemporaryDirectory() as tmpdir:
        input_path = os.path.join(tmpdir, f"input.{source_ext}")
        with open(input_path, "wb") as out_f:
            out_f.write(file_stream.read())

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

def extract_text(file_stream, ext: str) -> str:
    if ext == "txt":
        return file_stream.read().decode("utf-8", errors="replace")
    elif ext == "pdf":
        reader = PdfReader(file_stream)
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    elif ext == "docx":
        doc = Document(file_stream)
        return "\n".join(p.text for p in doc.paragraphs)
    elif ext == "pptx":
        prs = Presentation(file_stream)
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

    try:
        # Image -> Image or PDF
        if source in ("png", "jpeg"):
            img = Image.open(f.stream)
            if target in ("jpeg", "pdf") and img.mode in ("RGBA", "P"):
                img = img.convert("RGB")
            buf = BytesIO()
            fmt = "JPEG" if target == "jpeg" else target.upper()
            if fmt in ("PNG", "JPEG", "PDF"):
                img.save(buf, format=fmt)
                buf.seek(0)
                return send_file(buf, as_attachment=True, download_name=f"{base_name}.{target}")

        # High-fidelity DOCX / PPTX -> PDF via LibreOffice
        if source in ("docx", "pptx") and target == "pdf":
            buf = convert_with_libreoffice(f.stream, source, "pdf")
            return send_file(buf, as_attachment=True, download_name=f"{base_name}.pdf")

        # Document -> Document
        if source in ("txt", "pdf", "docx", "pptx"):
            text = extract_text(f.stream, source)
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

        return jsonify({"error": f"Conversion from {source} to {target} not supported yet"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == "__main__":
    app.run(debug=True, port=5000)