# File Interconverter

[![CI](https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml/badge.svg)](https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml)

**Live Demo:** [https://file-interconverter.vercel.app](https://file-interconverter.vercel.app)

Full-stack, stateless document and image interconverter supporting single-file conversion, batch ZIP conversion with `manifest.json`, and cross-format merging across **PDF, DOCX, PPTX, TXT, PNG, and JPEG**.

## Screenshots

<!-- TODO: Capture and commit screenshots under docs/screenshots/ -->
| Dark Mode | Light Mode | Mobile |
| :--- | :--- | :--- |
| `docs/screenshots/desktop-dark.png` *(placeholder)* | `docs/screenshots/desktop-light.png` *(placeholder)* | `docs/screenshots/mobile.png` *(placeholder)* |

## Architecture

```mermaid
flowchart LR
  User["Browser"] --> FE["Vercel Static Frontend\n(HTML/CSS/ES Modules + Strict CSP)"]
  FE -->|"HTTPS + CORS\n(X-Request-ID)"| API["Render Backend\n(Gunicorn + Flask)"]
  API --> MW["ProxyFix · Limiter · Security Headers\nJSON Logging · Error Envelope"]
  MW --> Val["Validators\n(Magic Bytes · Page/Pixel Caps · Zip-Bomb Guard)"]
  Val --> Reg["converters/ Registry\n(36 routes)"]
  Reg --> Eng1["Pillow · pypdf · pypdfium2\nReportLab · python-docx · python-pptx"]
  Reg --> Eng2["pdf2docx (PyMuPDF)"]
  Reg --> Eng3["LibreOffice headless\n(Isolated Profile · Semaphore · rlimits)"]
  Reg --> Eng4["Tesseract OCR"]
  Eng1 --> Mem["Ephemeral BytesIO / TempDir\n(Deleted on Request Exit)"]
  Eng2 --> Mem
  Eng3 --> Mem
  Eng4 --> Mem
```

For audit history and design details, see [`docs/DESIGN.md`](docs/DESIGN.md).

## Features

- **Single, Batch & Merge Modes:** Convert 1 file, batch 1–5 files into a ZIP containing `manifest.json`, or merge 2–5 files across formats into one output.
- **Full-Screen Workspace UI:** Responsive 3-column layout with persisted Dark/Light toggle, inline SVG emblem (`frontend/favicon.svg`), live `/health` warm-up backoff, `/formats`-driven matrix and warnings, XHR upload progress, `503` auto-retry (`Retry-After`), session-only download history, and pure-JS `manifest.json` inspection, server-driven conversion mode selector (`standard`/`ocr`/`high_quality`/`fast`), and contextual encrypted-PDF password input (show/hide toggle, cleared on success or queue clear, never logged).
- **Hardened Conversion Pipeline:** Magic-byte validation, OOXML zip-bomb checks (`ZIP_BOMB`), EXIF orientation normalization, alpha-to-white flattening for `JPEG`/`PDF`, DOCX headers/footers/text boxes/list markers, PPTX grouped shapes/speaker notes, metric-based PDF wrapping with Devanagari font fallback (`fonts-lohit-deva`), and isolated headless LibreOffice runs with process-group termination and POSIX `rlimit` caps.
- **Observability & Security:** Structured JSON logs (`X-Request-ID`, coarsened size buckets, `url_rule` routes, `error_type`-only failures), proxy-aware rate limiting, API security headers, strict `frontend/vercel.json` CSP (`default-src 'self'`, no `'unsafe-inline'`), and CI-enforced Ruff, ESLint, Prettier, `pip-audit`, pytest coverage (`>=80%`), Playwright E2E, and live Docker integration tests.

## API Endpoints

| Method | Path | Rate Limit Env | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Exempt | Liveness check (`{"status": "ok"}`) |
| `GET` | `/formats` | `RATELIMIT_FORMATS` | Conversion matrix, lossy notes, `modes`, `merge_warnings`, public limits, feature flags |
| `POST` | `/convert` | `RATELIMIT_CONVERT` | Single-file conversion (`file`, `target_format`, optional `mode`, optional `password`) |
| `POST` | `/convert-batch` | `RATELIMIT_BATCH` | Batch conversion (`files`, `target_format`, optional `mode`, optional `password`) returning ZIP + `manifest.json` |
| `POST` | `/merge` | `RATELIMIT_MERGE` | Cross-format merge (`files`, `target_format`, 2–`MAX_BATCH_FILES` files, optional `mode`, optional `password`) |

## Conversion Matrix (36 Routes)

Includes 30 non-identity routes and 6 identity pass-through/re-encode routes (`png→png`, `jpeg→jpeg`, `pdf→pdf`, `docx→docx`, `pptx→pptx`, `txt→txt`).

| Source → Target | Count | Engine / Library | Fidelity Notes |
| :--- | :---: | :--- | :--- |
| `PNG / JPEG → PNG / JPEG / PDF` | 6 | Pillow | EXIF auto-transpose; `RGBA`/`LA`/`PA`/transparent `P` flattened to white for `JPEG`/`PDF`; `JPEG` is lossy |
| `PNG / JPEG → DOCX` | 2 | Pillow + `python-docx` | EXIF auto-transpose; scaled to fit usable page width and height |
| `PNG / JPEG → PPTX` | 2 | Pillow + `python-pptx` | EXIF auto-transpose; proportionally centered on slide canvas |
| `PNG / JPEG → TXT` | 2 | `pytesseract` (Tesseract OCR) | English OCR; accuracy depends on image clarity |
| `DOCX / PPTX → PDF` | 2 | LibreOffice (`soffice --headless`) | High-fidelity layout; isolated profile and semaphore-limited |
| `PDF → DOCX` | 1 | `pdf2docx` (image fallback) | Complex layouts may differ; falls back to page images and logs `error_type` only |
| `PDF → PPTX` | 1 | `pypdfium2` + `python-pptx` | Lossy: rasterizes pages as image slides |
| `PDF / DOCX / PPTX / TXT → PNG / JPEG` | 8 | Normalized to PDF + `pypdfium2` + Pillow | Rasterized pages (ZIP archive for multi-page outputs) |
| `TXT → TXT / PDF / DOCX / PPTX` | 4 | Passthrough / ReportLab / `python-docx` / `python-pptx` | `stringWidth` wrapping; Devanagari font fallback (`fonts-lohit-deva`; basic shaping); `MAX_TXT_SLIDES` cap |
| `PDF → TXT` | 1 | `pypdf` (`pytesseract` fallback) | OCR runs when extracted text is empty |
| `DOCX → TXT / PPTX` | 2 | `python-docx` (+ `python-pptx`) | Text-only extraction: headers, footers, tables, text boxes (skipping `mc:Fallback`), list markers |
| `PPTX → TXT / DOCX` | 2 | `python-pptx` (+ `python-docx`) | Text-only extraction: text frames, tables, grouped shapes, speaker notes |
| `PDF → PDF`, `DOCX → DOCX`, `PPTX → PPTX` | 3 | Passthrough | Returns input bytes unchanged |

Cross-format merge (`POST /merge`) preserves visual layouts when targeting **PDF**; merging into **TXT/DOCX/PPTX** joins extracted text.

## Error Codes

Errors return `{"error": {"code": "...", "message": "..."}}` without raw exception text or tracebacks.

| Code | HTTP Status | Description |
| :--- | :---: | :--- |
| `VALIDATION_ERROR` | `400` | Missing upload, invalid count, slide limit exceeded, or invalid parameter |
| `UNSUPPORTED_FORMAT` | `400` | Source or target format outside supported allowlist |
| `CONTENT_MISMATCH` | `400` | Magic bytes/structure mismatch declared extension or corrupt input |
| `ZIP_BOMB` | `400` | OOXML archive failed entry, size, ratio, traversal, symlink, encryption, or nested-archive checks |
| `PDF_PASSWORD_REQUIRED` | `400` | Encrypted PDF uploaded without a password |
| `PDF_PASSWORD_INVALID` | `400` | Supplied PDF password failed decryption or exceeded 1024 chars |
| `TOO_MANY_PAGES` | `400` | PDF or merged output exceeds `MAX_PDF_PAGES` |
| `FILE_TOO_LARGE` | `413` | Single file or combined batch/merge upload exceeds byte cap |
| `NOT_FOUND` | `404` | Route does not exist |
| `METHOD_NOT_ALLOWED` | `405` | HTTP method not allowed |
| `RATE_LIMITED` | `429` | Per-IP limit exceeded (`Retry-After` set) |
| `SERVICE_BUSY` | `503` | LibreOffice concurrency semaphore saturated (`Retry-After` set) |
| `TIMEOUT` | `504` | Single, batch, or merge deadline exceeded |
| `CONVERSION_FAILED` | `500` | Unexpected conversion error |
| `INTERNAL_ERROR` | `500` | Unhandled server error |

## Environment Variables (`backend/config.py`)

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `MAX_FILE_SIZE_MB` | `15` | Per-file upload limit (min `1`) |
| `MAX_BATCH_FILES` | `5` | Max files per batch/merge (min `1`) |
| `MAX_BATCH_TOTAL_MB` | `50` | Combined batch/merge upload cap (min `1`) |
| `MAX_REQUEST_OVERHEAD_MB` | `5` | Multipart overhead added to `MAX_CONTENT_LENGTH` (min `1`) |
| `MAX_PDF_PAGES` | `30` | Max PDF pages per input or merged PDF (min `1`) |
| `MAX_IMAGE_PIXELS` | `25000000` | Pillow decompression-bomb guard (min `1000`) |
| `MAX_ZIP_ENTRIES` | `2000` | OOXML max archive entries (min `10`) |
| `MAX_ZIP_UNCOMPRESSED_MB` | `200` | OOXML max uncompressed size (min `1`) |
| `MAX_ZIP_COMPRESSION_RATIO` | `100` | OOXML max compression ratio for files `>=64 KB` (min `1`) |
| `LIBREOFFICE_TIMEOUT_SEC` | `90` | Subprocess timeout per `soffice` call (min `5`) |
| `LIBREOFFICE_CPU_LIMIT_SEC` | `90` | POSIX `RLIMIT_CPU` cap (min `1`) |
| `LIBREOFFICE_MEMORY_LIMIT_MB` | `1024` | POSIX `RLIMIT_AS` cap in MB; `0` disables (min `0`) |
| `LIBREOFFICE_ACQUIRE_TIMEOUT_SEC` | `5.0` | Wait time for LibreOffice semaphore slot (min `0.0`) |
| `LIBREOFFICE_RETRY_AFTER_SEC` | `10` | `Retry-After` seconds on `503 SERVICE_BUSY` (min `1`) |
| `BATCH_BUDGET_SEC` | `100` | Global deadline for `/convert-batch` (min `1`) |
| `MERGE_BUDGET_SEC` | `100` | Global deadline for `/merge` (min `1`) |
| `MAX_CONCURRENT_LIBREOFFICE` | `1` | Semaphore size for concurrent `soffice` processes (min `1`) |
| `PDF_RENDER_SCALE` | `2.0` | `pypdfium2` render scale factor (min `0.5`) |
| `MAX_TXT_SLIDES` | `100` | Max generated slides for `TXT → PPTX` (min `1`) |
| `ALLOWED_ORIGINS` | `https://file-interconverter.vercel.app,http://localhost:5173,http://localhost:3000,http://127.0.0.1:5500` | Comma-separated CORS origin allowlist |
| `TRUSTED_PROXY_COUNT` | `1` | Trusted reverse-proxy hop count for `ProxyFix`/XFF IP extraction (min `0`) |
| `RATELIMIT_STORAGE_URI` | `memory://` | Use Redis/Upstash URI in production; `memory://` logs a warning |
| `RATELIMIT_DEFAULT` | `120 per hour` | Default Flask-Limiter limit |
| `RATELIMIT_CONVERT` | `20 per minute` | Limit for `POST /convert` |
| `RATELIMIT_BATCH` | `10 per minute` | Limit for `POST /convert-batch` |
| `RATELIMIT_MERGE` | `10 per minute` | Limit for `POST /merge` |
| `RATELIMIT_FORMATS` | `60 per minute` | Limit for `GET /formats` |
| `FEATURE_OCR` | `true` | Reported by `/formats` feature flags |
| `FEATURE_LIBREOFFICE` | `true` | Reported by `/formats` feature flags |
| `FEATURE_PDF2DOCX` | `true` | Reported by `/formats` feature flags |
| `FLASK_DEBUG` | `false` | Local development only |
| `PORT` | `5000` | Flask dev server port (`Dockerfile` healthcheck defaults to `10000`) |

## Deployment Guide

### Backend (Render / Docker)

1. Deploy `backend/` using `backend/Dockerfile` (`python:3.11-slim-bookworm` with `libreoffice`, `fonts-dejavu`, `fonts-liberation`, `fonts-lohit-deva`, `tesseract-ocr`, and `curl`).
2. Set `ALLOWED_ORIGINS` to your deployed frontend origin (comma-separated, no trailing slashes).
3. Set `TRUSTED_PROXY_COUNT` to match the reverse-proxy hops in front of Gunicorn (`1` is typically right on Render; verify against real `X-Forwarded-For` headers).
4. Set `RATELIMIT_STORAGE_URI` to a shared Redis/Upstash URI in production so rate limits persist across workers/restarts.
5. Note: Free-tier Render instances sleep when idle; the first request can take ~40 seconds to wake up.

### Frontend API URL (Vercel)

The frontend reads the backend URL exclusively from `frontend/config.js` (`window.APP_CONFIG.API_BASE_URL`).

1. Open `frontend/config.js` and set `API_BASE_URL` to your live backend origin with **no trailing slash**.
2. Commit and push to GitHub. Because Vercel serves the static `frontend/` directory directly (no build-time env injection into `config.js`), updating `frontend/config.js` and redeploying updates the live URL.
3. Ensure `ALLOWED_ORIGINS` on Render includes the deployed Vercel origin. `backend/app.py` exposes `Content-Disposition`, `X-Request-ID`, `Retry-After`, and `X-RateLimit-*` via CORS `expose_headers`.
4. `frontend/vercel.json` enforces strict security headers and CSP (`connect-src 'self' https://*.onrender.com`). Update `connect-src` if you host the backend on a custom domain outside `*.onrender.com`.

> **Live backend:** `https://file-interconverter-api-v2.onrender.com` (verified 2026-12-31).

## Privacy & Security Notes

- **Ephemeral Processing:** Uploaded files are processed in memory (`BytesIO`) or scoped temporary directories deleted after each request. Application code does not persist uploaded files or log filenames/contents; hosting platforms may still retain standard HTTP access logs.
- **Dependency Advisory Note:** CI `pip-audit` currently ignores `CVE-2026-137940` (Pillow `13.0.0`, no upstream fix yet). It triggers only on `ImageMath` divide/modulo by `-1` against a mode-`I` TIFF; this API accepts PNG/JPEG only and does not use `ImageMath`.

## Local Development

### Backend

```bash
cd backend
pip install -r requirements.txt -r requirements-dev.txt
ruff check .
ruff format --check .
pytest -m unit --cov=. --cov-report=term-missing --cov-fail-under=80
python app.py
```

Run live container integration tests (`libreoffice` + `tesseract`):

```bash
docker build -t file-interconverter-api:local ./backend
docker run -d --name fi-api-local -p 127.0.0.1:10000:10000 -e PORT=10000 -e TRUSTED_PROXY_COUNT=0 file-interconverter-api:local
API_BASE_URL=http://127.0.0.1:10000 REQUIRE_INTEGRATION=1 pytest -m integration -v
docker rm -f fi-api-local
```

### Frontend

ES modules require HTTP rather than `file://`:

```bash
cd frontend
npm ci
npm run check
npx playwright install chromium
npm run test:e2e
npm run serve
```

## Contributing

See [`CONTRIBUTING.md`](CONTRIBUTING.md) for local checks, converter conventions, and PR guidelines.

## Licensing

No repository `LICENSE` file is present yet.

- `pdf2docx==0.5.8` depends on **PyMuPDF**, which is licensed under **AGPL-3.0** (commercial licensing is also offered by Artifex).
- Choose between **AGPL-3.0** (aligning with PyMuPDF for networked/SaaS deployment) or replacing `pdf2docx`/PyMuPDF before publishing under a permissive license such as MIT or Apache-2.0.