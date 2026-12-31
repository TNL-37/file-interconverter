# File Interconverter

[![CI](https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml/badge.svg)](https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml)

**Live Demo:** [https://file-interconverter.vercel.app](https://file-interconverter.vercel.app)

A full-stack document and image conversion web app supporting single-file conversion, batch conversion (ZIP download), and cross-format merging across **PDF, DOCX, PPTX, TXT, PNG, and JPEG**.

## Features

- **Single, Batch & Merge Modes:** Convert 1 file, batch-convert up to 5 files into a `.zip`, or merge 2–5 files of *different* formats into a single output.
- **Security & Validation:** Magic-byte content verification (never trusts extensions alone), 15 MB per-file cap, 30-page PDF limit, Pillow decompression-bomb guard, strict CORS allowlist, and `Flask-Limiter` rate limiting.
- **Isolated LibreOffice Execution:** Each headless `soffice` call uses a unique temporary `-env:UserInstallation` profile so concurrent requests never collide.
- **Modular Architecture:** `(source, target)` dispatch table in `backend/converters.py`, separated `validators.py`, and split frontend (`index.html`, `style.css`, `app.js`) with `AbortController` cancellation and ARIA live status updates.

## Architecture & Conversion Matrix

| Path | Engine / Library | Fidelity Notes |
| :--- | :--- | :--- |
| `DOCX / PPTX → PDF` | LibreOffice (`soffice --headless`) | High-fidelity layout preservation |
| `PDF → DOCX` | `pdf2docx` (image fallback) | Preserves structure on standard PDFs |
| `PDF → PPTX` | `pypdfium2` + `python-pptx` | Lossy: renders each PDF page as a slide image |
| `DOC / PDF → PNG / JPEG` | LibreOffice + `pypdfium2` | High-res rasterized pages (ZIP for multi-page) |
| `Image → TXT` / Scanned PDF | `pytesseract` (Tesseract OCR) | English OCR; accuracy depends on scan clarity |
| `TXT → PDF` | ReportLab (`DejaVuSans`) | Unicode-capable wrapped pagination |
| `DOCX ↔ PPTX` / `TXT → PPTX` | `python-docx` / `python-pptx` | Text-only extraction; paragraph-aware slide splitting |
| **Cross-Format Merge** | `pypdf` (`PdfWriter`) / text join | Visual layout preserved when merging to **PDF** |

## Limits & Privacy

- **Limits:** 15 MB per file, 30 pages max per PDF/merge, 5 files max per batch/merge, and 20 conversions/min per IP.
- **Proxy & Rate-Limit Storage:** Set `TRUSTED_PROXY_COUNT` to the number of reverse proxies in front of Gunicorn (`1` is typically the starting value for Render; increase to `2` if an extra CDN/proxy sits in front, verifying against your real `X-Forwarded-For` hop count). Set `RATELIMIT_STORAGE_URI` to a Redis/Upstash URI in production; omitting it falls back to per-worker `memory://` storage with a startup log warning.
- **Cold Start:** The backend runs on Render's free tier; the first request after idle periods may take ~40 seconds to wake up.
- **Privacy:** Uploaded files are processed in memory or ephemeral temporary directories deleted immediately after each request. Application code does not persist files, though standard hosting/platform access logs may retain request metadata.

## Frontend API URL (Vercel)

The frontend reads the backend URL exclusively from `frontend/config.js` (`window.APP_CONFIG.API_BASE_URL`).

1. Open `frontend/config.js` and set `API_BASE_URL` to your live backend origin with **no trailing slash**.
2. Commit and push to GitHub. Because Vercel serves the static `frontend/` directory directly (no build-time env injection into `config.js`), updating `frontend/config.js` and redeploying updates the live URL.
3. Ensure the deployed Vercel origin is listed in the backend `ALLOWED_ORIGINS` environment variable on Render.

> **TODO:** Confirm whether `https://file-interconverter-api.onrender.com` or `https://file-interconverter-api-v2.onrender.com` (or another URL) is the live Render backend URL.

## Local Development

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
pytest -v
python app.py