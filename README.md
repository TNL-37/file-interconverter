# File Interconverter

[![CI](https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml/badge.svg)]([https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml](https://github.com/TNL-37/file-interconverter/actions/workflows/ci.yml))
[![Version](https://img.shields.io/github/v/tag/TNL-37/file-interconverter?label=version)](https://github.com/TNL-37/file-interconverter/releases)
[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)

**Live Demo (v1.0.0 baseline until `upgrade/v2-platform` merges):** [https://file-interconverter.vercel.app](https://file-interconverter.vercel.app)
**v2 Platform Branch:** `upgrade/v2-platform` (base: `2978717`) | **Verified Checks:** 252 backend unit/contract tests (89.52% coverage), 15 Playwright E2E tests (including Edit Tools Studio & mobile 390×844 layout checks), 14 Docker integration tests at v1.0.0 baseline

Full-stack document and image interconverter featuring **189 conversion pathways across 18 formats**, a zero-upload **Local (Browser)** Web Worker mode, an optional **RQ/Redis async job queue**, and a dedicated **Edit Tools Studio** tab separate from the conversion workspace.

## Screenshots

> Screenshots below show the `v1.0.0` baseline UI prior to the v2 **Edit Tools** tab, `More…` format selector, and **Local (Browser)** processing bar.

| Dark Mode | Light Mode | Mobile |
| :--- | :--- | :--- |
| ![Desktop Dark Mode](docs/screenshots/desktop-dark.png) | ![Desktop Light Mode](docs/screenshots/desktop-light.png) | ![Mobile View](docs/screenshots/mobile.png) |

## Architecture

```mermaid
flowchart LR
  User["Browser"] --> FE["Static Frontend (Vercel)\nHTML/CSS/ES Modules + Strict CSP"]
  FE -->|"Zero-upload local mode"| WK["Web Worker (local-worker.js)\nOffscreenCanvas + vendored pdf-lib 1.17.1"]
  FE -->|"HTTPS + CORS (X-Request-ID)"| API["Flask Factory (create_app)\n8 Blueprints (routes/) + Gunicorn"]
  API --> MW["ProxyFix · Limiter (memory/Redis)\nSecurity Headers · JSON Logs · Error Envelope"]
  MW --> Val["Validators\nMagic Bytes · Page/Pixel/Cell Caps · Zip-Bomb Guard"]
  Val --> Svc["services/ + optional jobs/\nStreamed ZIP · RQ/Redis or Local Pool"]
  Svc --> Reg["converters/ Registry\n(189 pathways across 18 formats)"]
  Reg --> Eng1["Pillow (+ pillow-heif optional) · pypdf · pypdfium2"]
  Reg --> Eng2["ReportLab · python-docx · python-pptx · openpyxl"]
  Reg --> Eng3["markdown-it-py · offline HTMLParser · pdf2docx"]
  Reg --> Eng4["LibreOffice headless + Tesseract OCR"]
  Eng1 --> Mem["Ephemeral BytesIO / SpooledTempFile / TempDir"]
  Eng2 --> Mem
  Eng3 --> Mem
  Eng4 --> Mem
```

For architecture evolution, audit history, and benchmarks, see [`docs/DESIGN.md`](docs/DESIGN.md) and [`PROGRESS.md`](PROGRESS.md).

## Key Features

- **18 Formats, 189 Verified Conversion Pathways:** Covers `png`, `jpeg`, `webp`, `avif`, `bmp`, `tiff`, `ico`, `heic`/`heif` (optional codec), `pdf`, `docx`, `pptx`, `txt`, `md`, `html`, `xlsx`, `csv`, and `json`. Common targets stay in quick pills while additional formats sit in the compact `More…` dropdown, paired with live search inside **Formats Matrix**.
- **Dedicated Edit Tools Studio Tab:** Kept separate from format conversion so the main workspace stays uncluttered:
  - **Image Studio:** Live canvas preview, crop presets (`Full`, `1:1`, `4:3`, `16:9`, `3:4`) and manual `X/Y/W/H`, resize with aspect-ratio lock + presets (`1920/1280/800/512 px`), rotate (`90° L/R`, `180°`), flip (`H/V`), grayscale, quality/compression slider, metadata stripping, custom filename, and choice of **Local (Browser)** zero-upload mode or **Server API (`POST /image/edit`)**.
  - **PDF Tools:** Dedicated PDF compression (`low`/`balanced`/`high` + quality override) and splitting (`each`/`range`/`every_n` -> ZIP + `manifest.json`).
- **Browser-Side Zero-Upload Mode (`Local (Browser)`):** Classic Web Worker (`frontend/workers/local-worker.js`) with vendored `pdf-lib 1.17.1` (MIT) and `OffscreenCanvas` (with main-thread fallback) handles PNG/JPEG/WebP conversion, resizing, compression, and PDF merge/split/rotate on-device with no uploads, capability detection, cancellation, tracked Object URL cleanup, CSP `worker-src 'self'`, and explicit confirmation before switching to the server API.
- **Single, Batch & Merge Workspaces:** Single-file conversion, batch ZIP conversion with unique collision-free filenames + `manifest.json` (streamed via `SpooledTemporaryFile`), and cross-format merging with accessible Move Up / Move Down reordering.
- **Optional Async Job Queue (`QUEUE_MODE=off|local|redis`):** Disabled (`off`) by default so synchronous routes stay unchanged. When enabled, exposes `/jobs/*` with content/key idempotency, constant-time `X-Job-Token` ownership checks, bounded concurrency, transient `ServiceBusyError` retries, cancellation, failure sanitization, TTL artifact cleanup, and an optional `docker-compose.yml` `--profile queue` RQ worker.
- **Mobile & Touch Polish:** `100dvh` viewport sizing, `overflow-x: clip`, `touch-action: manipulation`, disabled heavy mobile sticky-bar blur (`<= 860px`), non-trapping matrix scrolling, `16px` mobile inputs to avoid iOS auto-zoom sticking, minimum `40–42px` tap targets, and `prefers-reduced-motion` support.
- **Hardened Pipeline & Resource Caps:** Magic-byte validation (including ICO), OOXML zip-bomb checks (`ZIP_BOMB`), lazy PDF rendering with pixel budgets (`MAX_RENDERED_PIXELS`), cached pre-serialized `/formats` JSON (`Cache-Control: no-store`), single-pass XLSX XML formula scanning + `MAX_SPREADSHEET_CELLS` cap, EXIF orientation handling, ICC/DPI preservation, Devanagari font fallback, structured conversion warnings (`X-Conversion-Warnings`), and isolated LibreOffice runs with process-group termination and POSIX `rlimit` caps.

## API Endpoints

| Method | Path | Rate Limit Env | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Exempt | Liveness check (`{"status": "ok"}`) |
| `GET` | `/ready` | Exempt | Readiness probe checking enabled engines without leaking paths or versions |
| `GET` | `/formats` | `RATELIMIT_FORMATS` | Cached JSON matrix, warnings, `modes`, limits, OCR languages, image codecs, feature flags, and `queue_mode` |
| `POST` | `/convert` | `RATELIMIT_CONVERT` | Single-file conversion (`file`, `target_format`, optional `mode`, `password`, `page_range`, `quality`, `output_name`, `ocr_lang`, `ocr_preprocess`, `ocr_auto_orient`, `strip_metadata`, `max_dim`, `rotate`, `sheet`, `delimiter`, `formula_mode`) |
| `POST` | `/convert-batch` | `RATELIMIT_BATCH` | Streamed batch conversion returning ZIP + `manifest.json` (`page_range` rejected) |
| `POST` | `/merge` | `RATELIMIT_MERGE` | Cross-format merge (`2–MAX_BATCH_FILES` files; `page_range` rejected) |
| `POST` | `/image/edit` | `RATELIMIT_CONVERT` | Crop, resize, rotate, flip, grayscale, strip metadata, and re-encode images (returns `X-Output-Dimensions` & size headers) |
| `POST` | `/pdf/compress` | `RATELIMIT_CONVERT` | Compress embedded PDF images/streams preserving searchable text (`level=low|balanced|high`, optional `quality`) |
| `POST` | `/pdf/split` | `RATELIMIT_CONVERT` | Split PDF (`each`, `range`, or `every_n`) into ZIP + `manifest.json` |
| `POST` | `/pdf/info` | `RATELIMIT_CONVERT` | Return PDF page count, dimensions, rotations, and PNG thumbnails |
| `POST` | `/pdf/organize` | `RATELIMIT_CONVERT` | Reorder, duplicate, rotate independently, or remove PDF pages without mutating input |
| `POST` | `/spreadsheet/sheets` | `RATELIMIT_CONVERT` | List worksheet names inside an uploaded XLSX workbook |
| `GET` | `/jobs/metrics` | `RATELIMIT_FORMATS` | Aggregate async queue counts and active `QUEUE_MODE` (no IDs or filenames) |
| `POST` | `/jobs/convert` | `RATELIMIT_CONVERT` | Enqueue async single conversion (returns `202` + `X-Job-Token`, or `200` on duplicate idempotency hit; `503 QUEUE_DISABLED` when `off`) |
| `POST` | `/jobs/batch` | `RATELIMIT_BATCH` | Enqueue async batch ZIP job (returns `202` + `X-Job-Token`) |
| `GET` | `/jobs/<job_id>` | `RATELIMIT_FORMATS` | Poll job status (`X-Job-Token` required) |
| `POST` | `/jobs/<job_id>/cancel` | `RATELIMIT_CONVERT` | Request cancellation and remove artifacts (`X-Job-Token` required) |
| `GET` | `/jobs/<job_id>/download` | `RATELIMIT_FORMATS` | Download completed artifact before TTL expiration (`X-Job-Token` required) |

## Conversion Pathways Overview (189 Routes)

Exact route availability, engines, lossy flags, and warnings are served live by `GET /formats` (`heic`/`heif` routes appear automatically when `pillow-heif==1.9.0` is installed).

| Category | Examples | Primary Engines | Notes |
| :--- | :--- | :--- | :--- |
| Raster Images | `png`, `jpeg`, `webp`, `avif`, `bmp`, `tiff`, `heic`/`heif` ↔ each other, `pdf`, `docx`, `pptx`, `txt` | Pillow (+ `pillow-heif` optional), `pytesseract` | Multi-page TIFF support (capped by `MAX_IMAGE_FRAMES`), EXIF transpose, ICC/DPI retention, alpha flattened to white for non-alpha targets |
| Favicons (ICO) | Any supported image ↔ `ico` | Pillow | Multi-size square icon (`16–256 px`) preserving alpha; magic-byte validation |
| PDF Workflows | `pdf` ↔ `docx`, `pptx`, `txt`, `md`, images, searchable `pdf` | `pypdf`, `pypdfium2`, `pdf2docx`, `pytesseract` | Lazy rendering, `auto`/`editable`/`layout` warnings, `mode=ocr` searchable PDFs with preprocessing & OSD auto-orientation |
| Office Documents | `docx`/`pptx` ↔ `pdf`, `txt`, `md`, `html`, images | LibreOffice headless, `python-docx`, `python-pptx` | `docx→html`, `docx→md`, `pptx→md`, headers/footers/tables/notes extraction; isolated `soffice` profile & semaphore |
| Spreadsheets & JSON | `xlsx` ↔ `csv`/`json`/`pdf`, `csv` ↔ `json`/`pdf`/`xlsx`, `json` → `pdf`/`txt` | `openpyxl`, `csv`, `json`, ReportLab | Multi-sheet ZIP export, delimiter sniff/override, formula neutralization, single-pass XML formula scan, `MAX_SPREADSHEET_CELLS` cap |
| Markdown & Offline HTML | `txt` ↔ `md`/`html`, `md` → `html`/`pdf`/`docx`, `html` → `pdf`/`txt`/`md` | `markdown-it-py` (`html=False`), allowlist `HTMLParser`, ReportLab | Offline allowlist strips `<script>`, `<style>`, `<iframe>`, `<svg>`, `<embed>`; generated HTML embeds a strict CSP |

## Verified Benchmarks (Windows Dev Host, Python 3.14.7)

- **PDF render → ZIP** (15 synthetic pages, `scale=2.0`, 5.10 MB ZIP): OS peak RSS dropped from **230.70 MB → 134.59 MB (-41.7%)** with lazy rendering + spooled ZIP.
- **`/formats` JSON cache** (200 iterations, `bench_phase7.py`): **59.94 ms → 0.98 ms (61.1× speedup)** while keeping `Cache-Control: no-store`.
- **Streamed batch ZIP** (4 files, 15.26 MB input → 11.49 MB ZIP): buffered 470.75 ms / 23.01 MB vs streamed **451.6 ms / 18.83 MB (-18.2% Python peak)**.
- **XLSX single-pass XML formula skip** (2000×12 sheet): double-open 730.48 ms → optimized **394.71 ms (46.0% faster)**.
- **`/image/edit` pipeline** (1200×800 PNG → rotate 90°, flip H, crop 600×900, resize 400×600 WebP `q=80`): **115.71 ms** (5,691 B → 568 B).

## Error Codes

Errors return `{"error": {"code": "...", "message": "..."}}` without raw exception text or tracebacks.

| Code | HTTP Status | Description |
| :--- | :---: | :--- |
| `VALIDATION_ERROR` | `400` | Missing upload, invalid count, cell/row/slide limit exceeded, or invalid parameter |
| `UNSUPPORTED_FORMAT` | `400` | Source or target format outside supported allowlist |
| `CONTENT_MISMATCH` | `400` | Magic bytes or internal structure do not match declared extension or corrupt input |
| `ZIP_BOMB` | `400` | OOXML archive failed entry, size, ratio, traversal, symlink, encryption, or nested-archive checks |
| `PDF_PASSWORD_REQUIRED` | `400` | Encrypted PDF uploaded without a password |
| `PDF_PASSWORD_INVALID` | `400` | Supplied PDF password failed decryption or exceeded 1024 chars |
| `TOO_MANY_PAGES` | `400` | PDF or merged output exceeds `MAX_PDF_PAGES` |
| `FORBIDDEN` | `403` | Invalid or missing `X-Job-Token` for an async job |
| `NOT_FOUND` | `404` | Route or job ID does not exist |
| `METHOD_NOT_ALLOWED` | `405` | HTTP method not allowed |
| `JOB_EXPIRED` | `410` | Completed async job artifact expired and was cleaned up |
| `FILE_TOO_LARGE` | `413` | Single file or combined batch/merge upload exceeds byte cap |
| `RATE_LIMITED` | `429` | Per-IP limit exceeded (`Retry-After` set) |
| `SERVICE_BUSY` | `503` | LibreOffice concurrency semaphore or async queue saturated (`Retry-After` set) |
| `QUEUE_DISABLED` | `503` | Async `/jobs/*` endpoint called while `QUEUE_MODE=off` |
| `TIMEOUT` | `504` | Single, batch, or merge deadline exceeded |
| `CONVERSION_FAILED` | `500` | Unexpected conversion error |
| `INTERNAL_ERROR` | `500` | Unhandled server error |

## Environment Variables (`backend/config.py`)

See [`backend/.env.example`](backend/.env.example) for the complete template including `GUNICORN_*` tuning variables (verified against code by `backend/tests/test_contracts.py`).

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `MAX_FILE_SIZE_MB` | `15` | Per-file upload limit (min `1`) |
| `MAX_BATCH_FILES` | `5` | Max files per batch/merge (min `1`) |
| `MAX_BATCH_TOTAL_MB` | `50` | Combined batch/merge upload cap (min `1`) |
| `MAX_REQUEST_OVERHEAD_MB` | `5` | Multipart overhead added to `MAX_CONTENT_LENGTH` (min `1`) |
| `MAX_PDF_PAGES` | `30` | Max PDF pages per input or merged PDF (min `1`) |
| `MAX_IMAGE_PIXELS` | `25000000` | Pillow decompression-bomb guard (min `1000`) |
| `MAX_RENDERED_PIXELS` | `180000000` | Cumulative pixel cap when rasterizing multi-page PDFs |
| `MAX_SPREADSHEET_ROWS` | `50000` | Max rows read from an XLSX workbook |
| `MAX_SPREADSHEET_COLS` | `256` | Max columns read per spreadsheet row |
| `MAX_SPREADSHEET_SHEETS` | `25` | Max worksheets allowed per XLSX workbook |
| `MAX_SPREADSHEET_CELLS` | `250000` | Max total cells scanned across selected worksheets (min `100`) |
| `MAX_IMAGE_FRAMES` | `30` | Max frames allowed in multi-page TIFF inputs |
| `MAX_ZIP_ENTRIES` | `2000` | OOXML max archive entries (min `10`) |
| `MAX_ZIP_UNCOMPRESSED_MB` | `200` | OOXML max uncompressed size (min `1`) |
| `MAX_ZIP_COMPRESSION_RATIO` | `100` | OOXML max compression ratio for files `>=64 KB` (min `1`) |
| `LIBREOFFICE_TIMEOUT_SEC` | `90` | Subprocess timeout per `soffice` call (min `5`) |
| `LIBREOFFICE_CPU_LIMIT_SEC` | `90` | POSIX `RLIMIT_CPU` cap (min `1`) |
| `LIBREOFFICE_MEMORY_LIMIT_MB` | `1024` | POSIX `RLIMIT_AS` cap in MB; `0` disables (min `0`) |
| `LIBREOFFICE_ACQUIRE_TIMEOUT_SEC` | `5.0` | Wait time for LibreOffice semaphore slot (min `0.0`) |
| `LIBREOFFICE_RETRY_AFTER_SEC` | `10` | `Retry-After` seconds on `503 SERVICE_BUSY` (min `1`) |
| `BATCH_BUDGET_SEC` | `100` | Global deadline for `/convert-batch` and async jobs (min `1`) |
| `MERGE_BUDGET_SEC` | `100` | Global deadline for `/merge` (min `1`) |
| `MAX_CONCURRENT_LIBREOFFICE` | `1` | Semaphore size for concurrent `soffice` processes (min `1`) |
| `PDF_RENDER_SCALE` | `2.0` | `pypdfium2` render scale factor (min `0.5`) |
| `MAX_TXT_SLIDES` | `100` | Max generated slides for `TXT → PPTX` (min `1`) |
| `ALLOWED_ORIGINS` | `https://file-interconverter.vercel.app,http://localhost:5173,http://localhost:3000,http://127.0.0.1:5500` | Comma-separated CORS origin allowlist |
| `TRUSTED_PROXY_COUNT` | `1` | Trusted reverse-proxy hop count for `ProxyFix`/XFF IP extraction (min `0`) |
| `RATELIMIT_STORAGE_URI` | `memory://` | Use Redis/Upstash URI in production (`redis==7.4.1` bundled); `memory://` logs a warning |
| `RATELIMIT_DEFAULT` | `120 per hour` | Default Flask-Limiter limit |
| `RATELIMIT_CONVERT` | `20 per minute` | Limit for `/convert`, `/image/edit`, `/pdf/*`, `/spreadsheet/sheets`, `/jobs/convert`, `/jobs/<id>/cancel` |
| `RATELIMIT_BATCH` | `10 per minute` | Limit for `/convert-batch` and `/jobs/batch` |
| `RATELIMIT_MERGE` | `10 per minute` | Limit for `/merge` |
| `RATELIMIT_FORMATS` | `60 per minute` | Limit for `/formats`, `/jobs/metrics`, `/jobs/<id>`, `/jobs/<id>/download` |
| `FEATURE_OCR` | `true` | Reported by `/formats` and checked by `/ready` |
| `FEATURE_LIBREOFFICE` | `true` | Reported by `/formats` and checked by `/ready` |
| `FEATURE_PDF2DOCX` | `true` | Reported by `/formats` and checked by `/ready` |
| `QUEUE_MODE` | `off` | Async job mode: `off`, `local` (bounded thread pool), or `redis` (RQ worker) |
| `REDIS_URL` | `""` | Redis connection URI required when `QUEUE_MODE=redis` |
| `QUEUE_NAME` | `fi-conversions` | RQ queue name for async jobs |
| `QUEUE_MAX_WORKERS` | `2` | Worker thread count when `QUEUE_MODE=local` |
| `QUEUE_JOB_TTL_SEC` | `900` | Expiration TTL for completed job artifacts (min `30`) |
| `QUEUE_MAX_RETRIES` | `2` | Max retry count on transient `ServiceBusyError` |
| `QUEUE_MAX_JOBS` | `100` | Max queued/processing jobs before returning `503 SERVICE_BUSY` |
| `FLASK_DEBUG` | `false` | Local development only |
| `PORT` | `5000` | Flask dev server port (`Dockerfile` / `gunicorn.conf.py` default to `10000`) |

## Deployment Guide

### Backend (Render / Docker)

1. Deploy `backend/` with `backend/Dockerfile` (or [`render.yaml`](render.yaml)); base image pinned to `python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017` with `tesseract-ocr-hin` and `tesseract-ocr-osd` included.
2. Optional codecs/workers are listed in `backend/requirements-optional.txt` (`pillow-heif==1.9.0`, `rq>=2.0`).
3. Set `ALLOWED_ORIGINS` to your deployed frontend origin (comma-separated, no trailing slashes) and adjust `TRUSTED_PROXY_COUNT` to match reverse-proxy hops.
4. Set `RATELIMIT_STORAGE_URI` to a shared Redis/Upstash URI in production so rate limits persist across workers.
5. Free-tier Render instances typically sleep when idle; the first request after idle periods may take ~40 seconds to wake up.

### Frontend API URL (Vercel)

The frontend reads the backend URL from `frontend/config.js` (`window.APP_CONFIG.API_BASE_URL`).

1. Set `API_BASE_URL` with **no trailing slash** and redeploy Vercel.
2. Ensure `ALLOWED_ORIGINS` includes the frontend origin; CORS exposes download, request ID, rate-limit, warning, size-reduction, job-token, and output-dimension headers.
3. `frontend/vercel.json` enforces strict CSP (`default-src 'self'; script-src 'self'; worker-src 'self'; style-src 'self'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self' https://*.onrender.com; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'`). Update `connect-src` if hosting the API on a custom domain outside `*.onrender.com`.

## Privacy & Security Notes

- **Zero-Upload Local Mode:** Operations run in **Local (Browser)** mode (PNG/JPEG/WebP convert/resize/crop/rotate/flip/grayscale, PDF merge/split/rotate) stay inside the browser tab and do not upload files to the server.
- **Ephemeral Server Processing:** Server-side uploads are processed in memory, spooled temp files, or scoped temp directories removed on request/job exit (`QUEUE_JOB_TTL_SEC` for async mode). Application logs omit filenames, passwords, and file contents.
- **Pillow Mode-I Advisory Note:** CI `pip-audit` ignores `CVE-2026-137940` (Pillow `13.0.0`, `ImageMath` divide/modulo by `-1` on mode-`I` TIFF). Although TIFF is supported in v2, `backend/converters/image.py` normalizes mode-`I` images directly without invoking `ImageMath`.
- **Dependency Pin Note:** Uses `pypdfium2==5.16.1`, `reportlab==5.2.0`, `gunicorn==27.0.1`, and `pytest-cov==7.1.0`.

## Local Development

### Backend

```bash
cd backend
cp .env.example .env
pip install -r requirements.txt -r requirements-dev.txt
# Optional HEIC/HEIF codec and RQ worker support:
# pip install -r requirements-optional.txt
ruff check .
ruff format --check .
pytest -m unit --cov=. --cov-report=term-missing --cov-fail-under=80
python benchmarks/bench_phase7.py
python app.py
```

Run with Docker Compose (optional Redis rate-limit store or RQ async worker):

```bash
docker compose up --build
# Shared Redis rate-limit store:
RATELIMIT_STORAGE_URI=redis://redis:6379/0 docker compose --profile redis up --build
# Async RQ worker + Redis:
QUEUE_MODE=redis REDIS_URL=redis://redis:6379/0 docker compose --profile queue up --build
```

Run live container integration tests (`libreoffice` + `tesseract`):

```bash
docker build -t file-interconverter-api:local ./backend
docker run -d --name fi-api-local -p 127.0.0.1:10000:10000 -e PORT=10000 -e TRUSTED_PROXY_COUNT=0 file-interconverter-api:local
API_BASE_URL=[http://127.0.0.1:10000](http://127.0.0.1:10000) REQUIRE_INTEGRATION=1 pytest -m integration -v
docker rm -f fi-api-local
```

### Frontend

ES modules and Web Workers require HTTP rather than `file://`:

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

This project is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see [`LICENSE`](LICENSE).

- `pdf2docx==0.5.8` depends on **PyMuPDF** (`AGPL-3.0`; commercial licensing is also offered by Artifex).
- Browser-side PDF operations vendor **`pdf-lib` 1.17.1 (MIT)** in `frontend/vendor/pdf-lib.min.js` — see `frontend/vendor/THIRD_PARTY_NOTICES.txt`.
