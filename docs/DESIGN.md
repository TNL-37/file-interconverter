# File Interconverter — Architecture & Audit (`docs/DESIGN.md`)

**Baseline commit:** `a515205` (`Run pytest via python -m so backend is on sys.path`)
**Audit date:** 2026-12-31

## 1. Current Architecture

- **Backend (`backend/`):** Flask + Gunicorn REST API (`app.py`, `converters.py`, `validators.py`) packaged in `backend/Dockerfile` (`python:3.11-slim` with `libreoffice`, `fonts-dejavu`, `fonts-liberation`, `tesseract-ocr`, `curl`). Stateless: files are processed in memory (`BytesIO`) or scoped `tempfile.TemporaryDirectory()` blocks and not persisted.
- **Frontend (`frontend/`):** Vanilla HTML/CSS/JS (`index.html`, `app.js`, `config.js`, `style.css`), deployed on Vercel.
- **Endpoints today:**
  - `GET /health` — returns `{"status": "ok"}`.
  - `POST /convert` — single file conversion (`20 per minute`).
  - `POST /convert-batch` — 1–5 files returned as a ZIP (`10 per minute`).
  - `POST /merge` — 2–5 files merged into one target (`10 per minute`).
  - Default rate limit: `120 per hour`, `storage_uri="memory://"`, keyed by `get_remote_address` (no `ProxyFix`).
- **Limits today:** `15 MB` per file, `5` files max per batch/merge, `MAX_CONTENT_LENGTH = 80 MB` (`5 * 15 MB + 5 MB`), `30` PDF pages, `Image.MAX_IMAGE_PIXELS = 25_000_000`, `90s` LibreOffice timeout, `120s` Gunicorn timeout (`--workers 2 --threads 4`).
- **Licensing note:** `pdf2docx==0.5.8` depends on `PyMuPDF` (`AGPL-3.0`). No `LICENSE` file exists yet.

## 2. Baseline Audit Results (Phase 0.1)

| Check | Result | Notes |
| :--- | :--- | :--- |
| Local venv Python | `Python 3.14.7` | Dockerfile & CI target `Python 3.11` |
| `ruff check backend` | `All checks passed!` | `ruff==0.11.2` |
| `ruff format --check backend` | `4 files would be reformatted` | `app.py`, `converters.py`, `validators.py`, `tests/test_api.py` |
| `pytest -v` (before installing missing deps) | Collection error | `ModuleNotFoundError: No module named 'flask_limiter'` |
| `pytest -v` (after installing 4 missing deps) | `9 passed, 1 warning in 2.55s` | `FutureWarning`: `fitz` API deprecated; keeping local `pillow==13.0.0` |
| Local system binaries | `soffice`, `tesseract`, `gs`: NOT FOUND | `pdftoppm` found via MiKTeX |
| Docker daemon | Not running | `dockerDesktopLinuxEngine` pipe not found |
| Dependency dry-run findings (Py 3.14) | Warnings observed | `pypdfium2==4.30.1` yanked (`crbug.com/387277993`); `pillow==11.1.0` falls back to `.tar.gz`; `pdf2docx==0.5.8` pulls `PyMuPDF-2.3`, `pymupdf-layout-2.3`, `pymupdf4llm-2.3`, `onnxruntime-1.32.0`, `opencv-python-headless-5.1.0.95`, `numpy-2.6.0` |

## 3. Current Conversion Matrix (`DISPATCH_TABLE`)

`backend/converters.py` defines **36 routes** (30 non-identity + 6 identity pass-through/re-encode routes).

| Source → Target | Count | Implementation / Engine | Fidelity Notes |
| :--- | :---: | :--- | :--- |
| `png/jpeg → png/jpeg/pdf` | 6 | Pillow (`_img_to_img_or_pdf`) | `RGBA`/`P` converted to `RGB` without white fill; no EXIF transpose |
| `png/jpeg → docx` | 2 | Pillow + `python-docx` (`images_to_docx`) | Scales width to `Inches(6.2)` only; no height fit |
| `png/jpeg → pptx` | 2 | Pillow + `python-pptx` (`images_to_pptx`) | Slide sized to first image aspect ratio (`0.35..2.0`) |
| `png/jpeg → txt` | 2 | `pytesseract` (`extract_text`) | English OCR only; no language param |
| `docx/pptx → pdf` | 2 | LibreOffice headless (`convert_with_libreoffice`) | Unique `-env:UserInstallation`; no process-group kill or `resource` caps |
| `pdf → docx` | 1 | `pdf2docx` with `pypdfium2` + `images_to_docx` fallback | Fallback catches broad `Exception` |
| `pdf → pptx` | 1 | `pypdfium2` (scale `2.0`) + `images_to_pptx` | Lossy image slides; slide size follows page 1 only |
| `pdf/docx/pptx/txt → png/jpeg` | 8 | `_to_pdf_bytes` + `pypdfium2` + `pack_images` | Single image or ZIP; `RGBA`→`JPEG` without white fill |
| `txt → txt/pdf/docx/pptx` | 4 | `extract_text` + ReportLab / `python-docx` / `python-pptx` | ReportLab fixed `width=88` wrap; `DejaVuSans` or `arial.ttf` |
| `pdf → txt` | 1 | `pypdf` with `pypdfium2` + `pytesseract` OCR fallback | OCR runs only if extracted text is empty |
| `docx → txt/pptx` | 2 | `python-docx` (paragraphs + tables) | Misses headers/footers, text boxes, list markers |
| `pptx → txt/docx` | 2 | `python-pptx` (text frames + tables) | Misses grouped shapes and speaker notes |
| `pdf→pdf`, `docx→docx`, `pptx→pptx` | 3 | Identity pass-through | Returns input bytes unchanged |

**Total:** 36 routes (30 non-identity + 6 identity).

## 4. Phase 0.2 Audit Status

| Task | Current Status | Findings in Baseline Repo |
| :--- | :--- | :--- |
| A7 | Done (`19421a8`) | `converters/` package, `config.py`, `GET /formats`, `ConverterSpec` metadata, filename sanitization, 47 passing / 8 skipped regression & format tests |
| A1 | Done (`3e4e214`) | `frontend/index.html` loads `config.js` before `app.js`; `app.js` reads only `window.APP_CONFIG.API_BASE_URL`, checks `/health` on load; Vercel setup in `README.md` (live Render URL verified: `https://file-interconverter-api-v2.onrender.com`) |
| A2 | Done (`d424f63`) | `validate_zip_archive` + raw header null-byte guard in `validators.py` (entry count, declared & streamed size, ratio >=64 KB, traversal, symlinks, encrypted entries, nested archives) with `code=ZIP_BOMB`; 17 unit/API tests |
| A3 | Done (`9a4ae9b`) | `backend/rate_limit.py` adds `ProxyFix` (`TRUSTED_PROXY_COUNT`), right-indexed `X-Forwarded-For` IP derivation, `RATELIMIT_STORAGE_URI` memory-storage startup warning, exempt `/health`, JSON 429 + `Retry-After`; 13 unit/API tests |
| A4 | Done (`1f7acc3`) | Global `BATCH_BUDGET_SEC`/`MERGE_BUDGET_SEC` deadlines, `MAX_BATCH_TOTAL_MB` (50 MB), per-file `/convert-batch` `try/except` + `manifest.json`, `backend/gunicorn.conf.py`, LibreOffice semaphore returning `503` + `Retry-After` (custom `after_request` avoids Flask-Limiter overwriting `Retry-After`); 7 tests |
| A5 | Done (`5a6574c`) | Hardened LibreOffice runner: unique `-env:UserInstallation` URI per call, `--headless --norestore --nolockcheck --nodefault --nologo --nofirststartwizard`, `start_new_session` + `os.killpg` on POSIX timeouts/errors, POSIX `RLIMIT_CPU`/`RLIMIT_AS` caps, `finally` cleanup, sanitized errors; 6 unit tests |
| A6 | Done (`3d5602f`) | Centralized `backend/errors.py` with 15 documented codes returning `{"error": {"code": ..., "message": ...}}`, encrypted PDF detection, JSON HTTP/500 handlers hiding raw exception text; 13 tests |
| A8 | Done (`457945b`) | `backend/observability.py` adds `JsonLogFormatter`, `X-Request-ID` validation/echo, coarse `size_bucket`, `url_rule` routes, `error_type`-only failure logging; 14 test cases |
| A9 | Done (`7b637dc`) | `backend/pyproject.toml` (`unit`/`integration` markers, `fail_under = 80` vs 84% measured baseline), `conftest.py`, `test_integration_live.py`, and `.github/workflows/ci.yml` |
| A10 | Done (`d7d861d`) | Hardened `.github/workflows/ci.yml`, added `.github/dependabot.yml`, pinned `Dockerfile` to `python:3.11-slim-bookworm`, upgraded vulnerable pins (`flask`, `flask-cors`, `pillow`, `pypdf`, `pytest`); temporary `--ignore-vuln CVE-2026-137940` |
| A11 | Done (`f47cf82`) | ES modules (`frontend/modules/{api,zip,theme,ui}.js`), `/health` warm-up backoff, `503` auto-retry + manual Retry button, ESLint v9 + Prettier, Playwright smoke tests + `frontend-verify` CI job |
| A12 | Done (`5f6c814`) | EXIF auto-transpose + white-background alpha flattening, DOCX width+height fit, proportional centered PPTX placement, `MAX_TXT_SLIDES` cap, `stringWidth` wrap + Devanagari font fallback (`fonts-lohit-deva` / `Nirmala.ttc`), DOCX headers/footers/text boxes/list markers, PPTX grouped shapes/speaker notes, safe `pdf_to_docx` fallback log; 11 new tests |
| A13 | Done (`bc97f17`) | Rewrote `README.md` (Mermaid architecture diagram, screenshot placeholders, 36-route matrix, error codes, 32-var env table, Render/Vercel deploy guide, `AGPL-3.0` licensing note, B1/B2 API sync) and added `CONTRIBUTING.md` (pending `LICENSE` choice) |
| A14 | Done (`f8f3db3`) | Global API security headers + HTTPS-only HSTS in `backend/app.py`, explicit CORS `methods`/`allow_headers`/`expose_headers`, strict `frontend/vercel.json` CSP (no `'unsafe-inline'`), Playwright CSP violation test, and temp-file leak unit tests |
| A15 (UI Redesign) | Done | Full-screen Option 4 studio layout (3-column responsive shell, top nav, live `/health` & `/formats` views, XHR upload progress, session activity, in-browser `manifest.json` reader) + persisted Dark/Light mode toggle |
| B1 | Done (`33a88d4`) | Server-driven `modes` & `merge_warnings` in `GET /formats` (`backend/converters/options.py`), optional `mode` parameter across `/convert`, `/convert-batch`, and `/merge`, dynamic `#conversionModeSelect` UI, removed hardcoded JS warning notices, unit/API/E2E tests |
| B2 | Done (`8ad17ff`) | Password-protected PDF unlocking (`decrypt_pdf_if_encrypted` in `validators.py` + optional `password` form field on `/convert`, `/convert-batch`, `/merge`, 1024-char cap, never logged), contextual `#pdfPasswordRow` UI with show/hide & auto-clear, `errorCode` parsing in `api.js`, unit/API/E2E/integration tests |
| B3 | Done (`da61351`) | Optional 1-based PDF `page_range` selection (validated syntax, length/segment caps, order-preserving dedup, pre-conversion slicing on single `/convert`, rejected on non-PDF/batch/merge), `features.page_range` in `/formats`, `#pageRangeRow` UI, unit/API/E2E tests |
| B4 | Done | JPEG encoder `quality` parameter (10–100, `optimize=True`) plus `mode`-derived presets (`fast=65`, `standard=85`, `high_quality=95`), `image_quality` bounds + `features.jpeg_quality` in `/formats`, contextual `#imageQualityRow` slider UI, unit/API/E2E tests |
| B5 | Done | Accessible Move Up / Move Down queue reordering buttons in Merge/Batch modes (keyboard-safe, `aria-label`, disabled at bounds/busy), plus `rate_limit.py` unit test expansion above 90% coverage |
| B6 | Done | Custom output filename (`output_name`) across `/convert`, `/convert-batch`, and `/merge` with strict stem sanitization and server-enforced extension preservation (`features.output_name` in `/formats`), unit/API tests |
| B7 | Done | Allowlisted OCR language selection (`ocr_lang`) via `ContextVar` in `converters/options.py` propagated to `pytesseract.image_to_string(lang=...)`, `ocr_languages` + `features.ocr_lang` in `/formats`, unit/API tests |
| B8 | Done | Optional PDF metadata stripping (`strip_metadata=true`) via `strip_pdf_metadata()` in `converters/pdf.py` across `/convert`, `/convert-batch`, and `/merge` (`features.strip_metadata` in `/formats`), unit/API tests |
| B9 | Done | Optional proportional image resize (`max_dim` 100–4096 px) via `ContextVar` in `converters/options.py` applied with `Image.Resampling.LANCZOS` in `converters/image.py` (`image_max_dim` + `features.image_resize` in `/formats`), unit/API tests |
| B10 | Done | Optional clockwise PDF rotation (`rotate=90|180|270`) via `rotate_pdf_pages()` in `converters/pdf.py` across `/convert`, `/convert-batch`, and `/merge` (`features.pdf_rotate` in `/formats`), unit/API tests |
| B11 | Done | Removed duplicate filename sanitization call in `/convert` and consolidated B1–B12 feature flags in `/formats` |
| B12 | Done (`da61351`) | Thread-safe font registration with `threading.Lock` and candidate-keyed positive/negative caching (`_FONT_CACHE`, `reset_font_cache()`) in `backend/converters/text.py` + concurrency unit tests |
| C1 | Done | Added `mode`, `quality`, and `ocr_lang` to `_EVENT_KEYS` in `backend/observability.py` so `app.py` request context fields are emitted in JSON logs |
| C2 | Done | Added `backend/tests/test_contracts.py` verifying log-key parity, sensitive-key exclusion, `ERROR_CATALOG` docs parity, and `.env.example` coverage |
| C3 | Done | Added `backend/.env.example`, `docker-compose.yml`, and `render.yaml` matching current `config.py` and `gunicorn.conf.py` runtime settings |
| C4 | Done | Added `max_dim`, `strip_metadata`, and `rotate` to `_ALLOWED_CTX_KEYS` (`app.py`) and `_EVENT_KEYS` (`observability.py`) across `/convert`, `/convert-batch`, and `/merge`; confirmed image→PDF honors `max_dim` via `_save_image` with unit/API tests (`test_telemetry_c4.py`) |
| C5 | Planned | Shared Redis rate-limit option (`redis` dep + Compose profile) |
| C6 | Done | Pinned `backend/Dockerfile` base image to `python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254` (verified 2027-01-01) |
| C7 | Planned | Dependency hygiene (`pypdfium2==4.30.1` yanked → check `5.16.1`, `pillow==13.0.0` CVE re-check) |
| C8 | Done | Added exempt `GET /ready` probe checking enabled engines (`soffice`, `tesseract`, `pdf2docx`) without leaking paths/versions (`200 ready` / `503 degraded`) + unit tests (`test_readiness.py`) |
| C9–C15 | Planned | Docs sync, license (A13), `text.py` coverage (C12), FE audit/UX, security hardening |
| C16 | Done | Added `docker compose config -q` to `ci.yml` and expanded `test_integration_live.py` with `/ready` and B3–B10 container checks |
| C17 | Planned | Release cleanup, README screenshots, and v1.0.0 checklist |

## 5. Known Constraints & Open Questions

- Local machine has Python 3.14.7 without `soffice`, `tesseract`, `gs`, or a running Docker daemon; LibreOffice/Tesseract/Docker integration tests must run in Docker or CI until Docker Desktop is started.
- Live Render backend URL confirmed as `https://file-interconverter-api-v2.onrender.com` (2026-12-31). Need user confirmation on license choice (considering PyMuPDF `AGPL-3.0`) in **A13**.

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
| `FILE_TOO_LARGE` | `413` | Single file or combined batch/merge upload exceeds configured byte limits |
| `NOT_FOUND` | `404` | Route does not exist |
| `METHOD_NOT_ALLOWED` | `405` | HTTP method is not allowed for the route |
| `RATE_LIMITED` | `429` | Per-IP rate limit exceeded (`Retry-After` header set) |
| `SERVICE_BUSY` | `503` | LibreOffice concurrency semaphore saturated (`Retry-After` header set) |
| `TIMEOUT` | `504` | Single conversion, batch, or merge exceeded its time budget |
| `CONVERSION_FAILED` | `500` | Unexpected failure during conversion |
| `INTERNAL_ERROR` | `500` | Unhandled server error or unrecognized internal error code |
