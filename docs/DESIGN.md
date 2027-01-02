# File Interconverter — Architecture & Audit (`docs/DESIGN.md`)

**Baseline commit:** `a515205` (v1.0.0 tag: `9e22576`; v2 base: `2978717`)
**Initial audit date:** 2026-12-31
**Last synced:** 2027-01-02 (v2 Platform upgrade, `upgrade/v2-platform`)

## 1. Current Architecture (v2 Platform)

- **Backend (`backend/`):** Modular Flask app factory (`create_app()` in `app.py`) with Gunicorn (`gunicorn.conf.py`):
  - **Core:** `config.py`, `errors.py`, `extensions.py` (`RuntimeHooks`), `observability.py`, `rate_limit.py`, `validators.py`, `utilities/filenames.py`.
  - **Blueprints (`routes/`):** `health`, `formats`, `convert`, `batch`, `merge`, `pdf_tools`, `jobs`, `image_tools` (8 blueprints).
  - **Services (`services/`):** `archive.py` (streamed spooled ZIP + `manifest.json`), `cleanup.py` (`managed_spooled_file`, `managed_tempdir`), `conversion.py`, `processing.py` (`build_stream_download_response`, shared option parsing).
  - **Converters (`converters/`):** `image.py`, `markup.py`, `ocr.py`, `office.py`, `options.py`, `pdf.py`, `registry.py`, `spreadsheet.py`, `text.py` (9 modules; **189 pathways across 18 formats**, `heic`/`heif` gated by `pillow-heif==1.9.0`).
  - **Optional Async Queue (`jobs/`):** `models.py`, `store.py` (`InMemoryJobStore` & `RedisJobStore`), `worker.py` (bounded execution, transient `ServiceBusyError` retries, RQ worker entrypoint), `service.py` (`QUEUE_MODE=off|local|redis`, idempotency, constant-time `X-Job-Token` verification, TTL cleanup).
  - **Container & Ops:** `backend/Dockerfile` (`python:3.15-slim-bookworm`, LibreOffice, `tesseract-ocr`, `tesseract-ocr-hin`, `tesseract-ocr-osd`, `fonts-lohit-deva`, non-root `appuser`), `backend/requirements-optional.txt` (`pillow-heif==1.9.0`, `rq>=2.0`), `backend/.env.example`, `docker-compose.yml` (`--profile redis`, `--profile queue`), `render.yaml`.
- **Frontend (`frontend/`):** Vanilla HTML/CSS/ES Modules with strict `vercel.json` CSP (`worker-src 'self'`, no `'unsafe-inline'`):
  - **Modules (`frontend/modules/`):** `api.js`, `edit-studio.js` (dedicated **Edit Tools** tab: Image Studio & PDF Tools), `local-processor.js` (capability checks, cancellation, Object URL tracking), `local-zip.js` (CRC32 stored ZIP builder), `theme.js`, `ui.js`, `zip.js`.
  - **Worker & Vendor:** `frontend/workers/local-worker.js` (lazy `importScripts` loading vendored `frontend/vendor/pdf-lib.min.js` `1.17.1`, MIT).
  - **Mobile/Touch UX:** `100dvh`, `overflow-x: clip`, `touch-action: manipulation`, disabled heavy sticky-header blur at `<= 860px`, non-trapping matrix scrolling, `16px` inputs, `40–42px` tap targets, and `prefers-reduced-motion`.
- **Observability & Security:** Structured JSON logs (`JsonLogFormatter` in `observability.py`, `set_log_ctx` safe outside app context for async workers), `X-Request-ID`, coarsened `size_bucket`, `error_type`-only failures, contract-tested by `backend/tests/test_contracts.py`, and CORS exposing download, warning, rate-limit, size-reduction, job-token, and output-dimension headers.
- **Default Limits:** `15 MB`/file, `5` batch/merge files, `50 MB` combined (`55 MB` `MAX_CONTENT_LENGTH`), `30` PDF pages, `25M` image pixels, `180M` rendered PDF pixels, `50,000` spreadsheet rows / `256` cols / `25` sheets / `250,000` cells, `30` image frames, `2000` ZIP entries, `200 MB` uncompressed OOXML, `100x` ratio (`>=64 KB`), `90s` LibreOffice timeout, `100s` batch/merge budget, `120s` Gunicorn timeout.
- **Licensing:** GNU AGPL-3.0 (`LICENSE`); vendored `pdf-lib 1.17.1` is MIT (`frontend/vendor/THIRD_PARTY_NOTICES.txt`).

## 2. Baseline Audit Results (Phase 0.1)

| Check | Baseline Result | v2 Platform Result |
| :--- | :--- | :--- |
| Python | `3.14.7` local (`3.15` Docker/CI) | `3.14.7` local (`3.15` Docker/CI) |
| `ruff check` / `format --check` | Passed after initial format | Passed (75 files formatted) |
| Backend unit + contract tests | `9 passed` (post-dep install) | `252 passed`, `89.52%` coverage (`fail_under=80`) |
| Frontend checks + E2E | None at baseline | `npm run check` passed; `15 passed` Playwright E2E (incl. Edit Tools + mobile 390×844) |
| Local system binaries | `soffice`, `tesseract`, `gs` absent | Still absent locally; container/CI covers native engines |
| Docker daemon | Offline | Still offline locally; `docker-compose.yml` updated for `--profile queue` |

## 3. v2 Conversion Matrix Summary (`DISPATCH_TABLE`)

`backend/converters/registry.py` exposes **189 verified pathways** across **18 formats** (`png`, `jpeg`, `webp`, `avif`, `bmp`, `tiff`, `ico`, `heic`, `heif`, `pdf`, `docx`, `pptx`, `txt`, `md`, `html`, `xlsx`, `csv`, `json`). `heic`/`heif` routes are registered dynamically only when `pillow-heif` is importable.

- **Raster & Favicon Images:** Cross-conversions among `png`, `jpeg`, `webp`, `avif`, `bmp`, `tiff`, `heic`/`heif`, plus multi-size `ico` favicon roundtrips (`16–256 px`), and export to `pdf`, `docx`, `pptx`, `txt`.
- **PDF & Office:** `pdf` ↔ `docx`/`pptx`/`txt`/`md`/images/`pdf` (OCR searchable PDFs + `/pdf/{compress,split,info,organize}`), `docx`/`pptx` ↔ `pdf`/`txt`/`md`/`html`/images.
- **Spreadsheets & JSON:** `xlsx` ↔ `csv`/`json`/`pdf`, `csv` ↔ `json`/`pdf`/`xlsx`, `json` → `pdf`/`txt` (multi-sheet ZIP export, delimiter override, formula neutralization, single-pass XML formula skip).
- **Markup & Safe Offline HTML:** `txt` ↔ `md`/`html`, `md` → `html`/`pdf`/`docx`, `html` → `pdf`/`txt`/`md` (allowlist parser stripping scripts/styles/frames/SVG/embeds).
- **Dedicated Image Editing:** `POST /image/edit` applies rotate, flip, crop, resize (aspect lock), grayscale, metadata stripping, and format/quality re-encoding.

## 4. Implementation Status

### v1.0.0 Foundation (A1–C17)
Completed in baseline history prior to `2978717`: modular converters, zip-bomb guard, proxy-aware rate limiting, hardened LibreOffice runner, centralized error catalog, JSON observability, contract tests, `.env.example`, `docker-compose.yml`, `render.yaml`, strict CSP, `/ready` probe, AGPL-3.0 `LICENSE`, pre-flight UI validation, and `v1.0.0` release.

### v2 Platform Upgrade (`upgrade/v2-platform`, 10/10 Phases)
| Phase | Commit | Summary |
| :--- | :--- | :--- |
| Phase 1 | `0dfde01` | Repository inspection, backup branch, `PROGRESS.md` baseline |
| Phase 2 | `9af6ffa` | Collision-free filenames, lazy PDF rendering + pixel budgets (`-41.7%` OS peak RSS), `Pdf2DocxConverter.close()`, structured conversion warnings, ICC/DPI fidelity |
| Phase 3 | `8172cd4` | Flask app factory (`create_app()`), 8 Blueprints (`routes/`), `services/`, `extensions.py` (`RuntimeHooks`) |
| Phase 4 | `82e2396` | PDF tools (`/pdf/*`), spreadsheets (`xlsx`/`csv`/`json`/`pdf` + `/spreadsheet/sheets`), modern images (WebP/AVIF/BMP/TIFF/HEIC/HEIF), Markdown/offline HTML, OCR enhancements (searchable PDF, OSD, preprocess, lang warnings) |
| Phase 5 | `5a459d8` | Browser-side local Web Worker (`local-worker.js`, `local-processor.js`, `local-zip.js`, vendored `pdf-lib 1.17.1` MIT), zero-upload mode, capability checks, cancellation, Object URL cleanup, CSP `worker-src 'self'` |
| Phase 6 | `a81e2cc` | Optional async job queue (`backend/jobs/`, `backend/routes/jobs.py`), `QUEUE_MODE=off|local|redis` (RQ), idempotency, constant-time `X-Job-Token` checks, transient retries, cancellation, TTL cleanup, Compose `--profile queue` |
| Phase 7 | `7381780` | Streamed batch ZIPs (`build_stream_download_response`), cached `/formats` JSON (`61.1×` faster in Phase 9 run), single-pass XLSX XML formula skip (`46.0%` faster), `MAX_SPREADSHEET_CELLS` cap, `bench_phase7.py` |
| Phase 8A | `1bab313` | Extended `csv↔json`, `json→pdf/txt`, `txt→html`, `html→txt/md`, `docx→html`, `pptx→md`, `pdf→md`, multi-size `ico`, and `POST /image/edit` |
| Phase 8B | `25dae45` | Dedicated **Edit Tools** tab (`Image Studio` & `PDF Tools`), `More…` target dropdown, Matrix search, and smooth mobile/tablet one-finger scrolling |
| Phase 9 | `850ba91` | Unified regression & benchmark verification (`252 passed`, `89.52%` coverage, `15/15` E2E, `bench_phase7.py`, `/image/edit` benchmark) |
| Phase 10 | Pending commit | Final documentation sync (`README.md`, `docs/DESIGN.md`, `PROGRESS.md`) and full verification pass |

## 5. Known Constraints & Benchmarks

- **Benchmarks (Windows dev host, Python 3.14.7):**
  - PDF render → ZIP (15 pages, `scale=2.0`): OS peak RSS `230.70 MB → 134.59 MB` (`-41.7%`).
  - `/formats` JSON cache (200 iters): `59.94 ms → 0.98 ms` (`61.1×` faster).
  - Batch ZIP streaming (4 files, `15.26 MB` input → `11.49 MB` ZIP): `23.01 MB → 18.83 MB` Python peak (`-18.2%`), `470.75 ms → 451.6 ms`.
  - XLSX single-pass XML formula skip (`2000×12`): `730.48 ms → 394.71 ms` (`46.0%` faster).
  - `/image/edit` (`1200×800` PNG → rotated/flipped/cropped/resized `400×600` WebP `q=80`): `115.71 ms` (`5,691 B → 568 B`).
- **Environment notes:** Host lacks `soffice`, `tesseract`, `gs`, and a running Docker daemon; container/native engine tests execute in GitHub Actions CI. `pdf2docx` triggers a third-party `FutureWarning` for `fitz` deprecation inside its own package.
- **Pillow advisory note:** `CVE-2026-137940` requires `ImageMath` divide/modulo by `-1` on mode-`I` TIFF; `backend/converters/image.py` normalizes mode-`I` directly without `ImageMath`.

## 6. Error Code Catalog (A6)

All HTTP errors return `{"error": {"code": "...", "message": "..."}}` with safe, non-sensitive messages (raw exception text and tracebacks are never returned).

| Code | HTTP Status | Description |
| :--- | :---: | :--- |
| `VALIDATION_ERROR` | `400` | Missing upload, invalid batch/merge count, or invalid request parameter |
| `UNSUPPORTED_FORMAT` | `400` | Declared source or target format is outside the supported allowlist |
| `CONTENT_MISMATCH` | `400` | Magic bytes or internal structure do not match declared format (or corrupt file) |
| `ZIP_BOMB` | `400` | OOXML archive tripped entry, size, ratio, traversal, symlink, encryption, or nested-archive checks |
| `PDF_PASSWORD_REQUIRED` | `400` | Uploaded PDF is encrypted and no password was provided |
| `PDF_PASSWORD_INVALID` | `400` | Provided PDF password failed decryption |
| `TOO_MANY_PAGES` | `400` | PDF or merged output exceeds `MAX_PDF_PAGES` |
| `FORBIDDEN` | `403` | Invalid or missing job ownership token (`X-Job-Token`). |
| `NOT_FOUND` | `404` | Route or job does not exist |
| `METHOD_NOT_ALLOWED` | `405` | HTTP method is not allowed for the route |
| `JOB_EXPIRED` | `410` | Completed job artifact expired and was removed. |
| `FILE_TOO_LARGE` | `413` | Single file or combined batch/merge upload exceeds configured byte limits |
| `RATE_LIMITED` | `429` | Per-IP rate limit exceeded (`Retry-After` header set) |
| `SERVICE_BUSY` | `503` | LibreOffice concurrency semaphore or async queue saturated (`Retry-After` header set) |
| `QUEUE_DISABLED` | `503` | Async endpoints called while `QUEUE_MODE=off`. |
| `TIMEOUT` | `504` | Single conversion, batch, or merge exceeded its time budget |
| `CONVERSION_FAILED` | `500` | Unexpected failure during conversion |
| `INTERNAL_ERROR` | `500` | Unhandled server error or unrecognized internal error code |
