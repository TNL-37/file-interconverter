# \# File Interconverter

# 

# A fast, full-stack, all-to-all file converter web app with a minimal dark UI and an in-memory conversion engine.

# 

# \*\*Live App:\*\* \[https://file-interconverter.vercel.app](https://file-interconverter.vercel.app)  

# \*\*API Health:\*\* \[https://file-interconverter-api-v2.onrender.com/health](https://file-interconverter-api-v2.onrender.com/health)

# 

# \## Supported Formats (All-to-All)

# Convert any of the following formats into any other:

# \- \*\*Documents:\*\* `PDF`, `DOCX`, `PPTX`, `TXT`

# \- \*\*Images:\*\* `PNG`, `JPEG` / `JPG`

# 

# Multi-page document-to-image conversions automatically bundle all rendered pages into a `.zip` archive.

# 

# \## Tech Stack

# \- \*\*Frontend:\*\* Vanilla HTML/CSS/JS (Linear-inspired dark UI, drag-and-drop upload, smart format pills) hosted on \*\*Vercel\*\*

# \- \*\*Backend:\*\* Python + Flask + Gunicorn containerized with \*\*Docker\*\* and hosted on \*\*Render\*\*

# \- \*\*Conversion Engines:\*\*

# &#x20; - \*\*LibreOffice (`soffice`)\*\* — high-fidelity `DOCX`/`PPTX` → `PDF`

# &#x20; - \*\*`pypdfium2`\*\* — crisp `PDF` page rendering to `PNG`/`JPEG` and visual `PPTX` slides

# &#x20; - \*\*`pdf2docx`\*\* — layout-preserving `PDF` → `DOCX`

# &#x20; - \*\*Tesseract OCR (`pytesseract`)\*\* — text extraction from images and image-only PDFs

# &#x20; - \*\*Pillow, `python-docx`, `python-pptx`, ReportLab\*\* — image \& document assembly

# 

# \## Privacy

# All uploaded files are processed in memory or temporary directories and are never stored.

