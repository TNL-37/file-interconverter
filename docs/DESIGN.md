# File Interconverter — Architecture & Audit (`docs/DESIGN.md`)

**Baseline commit:** `a515205` (`Run pytest via python -m so backend is on sys.path`)
**Initial audit date:** 2026-12-31
**Last synced:** 2027-01-01

## 1. Current Architecture

- **Backend (`backend/`):** Modular Flask + Gunicorn REST API (`app.py`, `config.py`, `errors.py`, `observability.py`, `rate_limit.py`, `validators.py`, and `converters/{image,office,options,pdf,registry,text}.py`). Packaged in `backend/Dockerfile` pinned to `python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017` with `libreoffice`, `fonts-dejavu`, `fonts-liberation`, `fonts-lohit-deva`, `tesseract-ocr`, and `curl`, running as non-root `appuser`. Stateless: uploads are processed in `BytesIO` or scoped `tempfile.TemporaryDirectory()` / `finally`-cleaned temp directories and not persisted.
- **Ops & Deployment Templates:** `backend/.env.example`, `backend/gunicorn.conf.py`, `docker-compose.yml` (with optional `profiles: ["redis"]` service), and `render.yaml` Blueprint for Render (`https://file-interconverter-api-v2.onrender.com`).
- **Frontend (`frontend/`):** Vanilla HTML/CSS/ES Modules (`index.html`, `app.js`, `config.js`, `style.css`, `modules/{api,theme,ui,zip}.js`), deployed statically on Vercel with strict `frontend/vercel.json` CSP (`default-src 'self'`, no `'unsafe-inline'`).
- **Endpoints:**
  - `GET /health` — liveness check returning `{"status": "ok"}` (rate-limit exempt).
  - `GET /ready` — readiness probe verifying enabled engines (`soffice`, `tesseract`, `pdf2docx`) without leaking paths/versions; returns `200 ready` or `503 degraded` (rate-limit exempt).
  - `GET /formats` — returns the 36-route matrix, `modes`, `merge_warnings`, `image_quality`, `image_max_dim`, `ocr_languages`, public limits, and feature flags (`RATELIMIT_FORMATS`).
  - `POST /convert` — single-file conversion (`RATELIMIT_CONVERT`); supports optional `mode`, `password`, `page_range` (PDF only), `quality`, `output_name`, `ocr_lang`, `strip_metadata`, `max_dim`, and `rotate`.
  - `POST /convert-batch` — 1–`MAX_BATCH_FILES` files returned as a ZIP + `manifest.json` (`RATELIMIT_BATCH`); supports optional `mode`, `password`, `quality`, `output_name`, `ocr_lang`, `strip_metadata`, `max_dim`, and `rotate` (`page_range` rejected).
  - `POST /merge` — 2–`MAX_BATCH_FILES` files merged across formats (`RATELIMIT_MERGE`); supports optional `mode`, `password`, `quality`, `output_name`, `ocr_lang`, `strip_metadata`, `max_dim`, and `rotate` (`page_range` rejected).
- **Rate Limiting & Proxy Handling:** `ProxyFix` configured via `TRUSTED_PROXY_COUNT` with right-indexed `X-Forwarded-For` IP derivation (`backend/rate_limit.py`). Default limit `120 per hour`, `RATELIMIT_STORAGE_URI` defaults to `memory://` (logs a startup warning) and supports shared Redis via bundled `redis==7.4.1`.
- **Observability:** Structured single-line JSON logs (`JsonLogFormatter` in `backend/observability.py`) with `X-Request-ID`, `url_rule` routes, coarsened `size_bucket`, `error_type`-only failure logging, and request option telemetry (`mode`, `quality`, `ocr_lang`, `max_dim`, `strip_metadata`, `rotate`) guarded by `backend/tests/test_contracts.py`.
- **Limits (defaults):** `15 MB` per file, `5` files max per batch/merge, `50 MB` combined batch/merge cap (`MAX_CONTENT_LENGTH = 55 MB` with `5 MB` overhead), `30` PDF pages, `Image.MAX_IMAGE_PIXELS = 25_000_000`, `2000` ZIP entries, `200 MB` uncompressed OOXML cap, `100x` compression ratio (`>=64 KB`), `90s` LibreOffice timeout, `100s` batch/merge budgets, `120s` Gunicorn timeout (`--workers 2 --threads 4`).
- **Licensing:** Repository licensed under **GNU AGPL-3.0** (`LICENSE`), aligning with `pdf2docx==0.5.8` / `PyMuPDF` (**C11**).

## 2. Baseline Audit Results (Phase 0.1)

| Check | Result | Notes |
| :--- | :--- | :--- |
| Local venv Python | `Python 3.14.7` | Baseline targeted `Python 3.11`; current Dockerfile & CI run `Python 3.15` |
| `ruff check backend` | `All checks passed!` | `ruff==0.11.2` |
| `ruff format --check backend` | `4 files would be reformatted` | Resolved in subsequent commits (`41 files already formatted`) |
| `pytest -v` (before installing missing deps) | Collection error | `ModuleNotFoundError: No module named 'flask_limiter'` |
| `pytest -v` (baseline after installing deps) | `9 passed, 1 warning in 2.55s` | Current suite: `221 unit passed` (`95.40%` coverage) + `14 integration` + `11 Playwright E2E` |
| Local system binaries | `soffice`, `tesseract`, `gs`: NOT FOUND | `pdftoppm` found via MiKTeX |
| Docker daemon | Not running | `dockerDesktopLinuxEngine` pipe not found |
| Dependency dry-run findings (Py 3.14) | Warnings observed | `pypdfium2==4.30.1` yanked (`crbug.com/387277993`); `pillow==13.0.0` temporarily ignores `CVE-2026-137940`; `pdf2docx==0.5.8` pulls `PyMuPDF` (`AGPL-3.0`) |

## 3. Current Conversion Matrix (`DISPATCH_TABLE`)

`backend/converters/registry.py` defines **36 routes** (30 non-identity + 6 identity pass-through/re-encode routes).

| Source → Target | Count | Implementation / Engine | Fidelity Notes |
| :--- | :---: | :--- | :--- |
| `png/jpeg → png/jpeg/pdf` | 6 | Pillow (`convert_image_bytes`) | EXIF auto-transpose; alpha flattened to white for `JPEG`/`PDF`; honors `quality` & `max_dim` |
| `png/jpeg → docx` | 2 | Pillow + `python-docx` (`images_to_docx`) | EXIF auto-transpose; fits usable page width and height |
| `png/jpeg → pptx` | 2 | Pillow + `python-pptx` (`images_to_pptx`) | EXIF auto-transpose; proportionally centered on slide canvas |
| `png/jpeg → txt` | 2 | `pytesseract` (`extract_text`) | Allowlisted `ocr_lang` selection (default `eng`); depends on scan clarity |
| `docx/pptx → pdf` | 2 | LibreOffice headless (`convert_with_libreoffice`) | Unique `-env:UserInstallation`, semaphore, `os.killpg` + POSIX `rlimit` caps |
| `pdf → docx` | 1 | `pdf2docx` with `pypdfium2` + `images_to_docx` fallback | Fallback logs `error_type` only |
| `pdf → pptx` | 1 | `pypdfium2` + `images_to_pptx` | Lossy image slides; slide size follows page 1 aspect ratio |
| `pdf/docx/pptx/txt → png/jpeg` | 8 | `_to_pdf_bytes` + `pypdfium2` + `pack_images` | Single image or ZIP; alpha flattened to white for `JPEG`; honors `mode`, `quality`, `max_dim` |
| `txt → txt/pdf/docx/pptx` | 4 | Passthrough / ReportLab / `python-docx` / `python-pptx` | `stringWidth` wrap; thread-safe cached Devanagari font fallback (`fonts-lohit-deva` / `Nirmala.ttc`); `MAX_TXT_SLIDES` cap |
| `pdf → txt` | 1 | `pypdf` with `pypdfium2` + `pytesseract` OCR fallback | Supports `mode=ocr` and allowlisted `ocr_lang` |
| `docx → txt/pptx` | 2 | `python-docx` (extract_text) | Includes headers/footers, tables, text boxes (skipping `mc:Fallback`), list markers |
| `pptx → txt/docx` | 2 | `python-pptx` (extract_text) | Includes text frames, tables, grouped shapes, speaker notes |
| `pdf→pdf`, `docx→docx`, `pptx→pptx` | 3 | Identity pass-through | Returns bytes unchanged unless `page_range`, `rotate`, or `strip_metadata` is requested |

**Total:** 36 routes (30 non-identity + 6 identity).

## 4. Implementation Status

| Task | Current Status | Notes |
| :--- | :--- | :--- |
| A7 | Done (`19421a8`) | `converters/` package, `config.py`, `GET /formats`, `ConverterSpec` metadata, filename sanitization |
| A1 | Done (`3e4e214`, `58af874`) | `frontend/config.js` single source of truth pointing to live Render `api-v2` URL |
| A2 | Done (`d424f63`) | `validate_zip_archive` + raw header null-byte guard in `validators.py` (`code=ZIP_BOMB`) |
| A3 | Done (`9a4ae9b`) | `backend/rate_limit.py` (`ProxyFix`, right-indexed XFF IP, memory-storage warning, exempt `/health`, JSON `429` + `Retry-After`) |
| A4 | Done (`1f7acc3`) | `BATCH_BUDGET_SEC`/`MERGE_BUDGET_SEC`, `MAX_BATCH_TOTAL_MB`, per-file `/convert-batch` `manifest.json`, `gunicorn.conf.py`, semaphore `503` + `Retry-After` |
| A5 | Done (`5a6574c`) | Hardened LibreOffice runner (unique profile URI, `start_new_session` + `os.killpg`, POSIX `RLIMIT_CPU`/`RLIMIT_AS`, cleanup) |
| A6 | Done (`3d5602f`) | Centralized `backend/errors.py` with 15 documented codes returning `{"error": {"code": ..., "message": ...}}` |
| A8 | Done (`457945b`) | `backend/observability.py` (`JsonLogFormatter`, `X-Request-ID`, `size_bucket`, `url_rule` routes, `error_type`-only failures) |
| A9 | Done (`7b637dc`) | `backend/pyproject.toml` (`unit`/`integration` markers, `fail_under = 80`), `conftest.py`, `test_integration_live.py`, `ci.yml` |
| A10 | Done (`d7d861d`) | Hardened `.github/workflows/ci.yml`, `.github/dependabot.yml`, `pip-audit` job (temporary `--ignore-vuln CVE-2026-137940`) |
| A11 | Done (`f47cf82`) | ES modules (`frontend/modules/{api,zip,theme,ui}.js`), `/health` warm-up backoff, `503` auto-retry + manual Retry button, ESLint v9, Prettier, Playwright E2E |
| A12 | Done (`5f6c814`) | EXIF transpose, white alpha flattening, DOCX width+height fit, centered PPTX placement, `MAX_TXT_SLIDES`, `stringWidth` wrap + Devanagari fallback, rich DOCX/PPTX extraction |
| A13 | Done (`bc97f17`) | Rewrote `README.md` and added `CONTRIBUTING.md` (pending `LICENSE` decision in **C11**) |
| A14 | Done (`f8f3db3`) | Global API security headers + HTTPS HSTS, explicit CORS `expose_headers`, strict `vercel.json` CSP, CSP E2E & temp-leak unit tests |
| A15 (UI Redesign) | Done | Full-screen 3-column studio layout, live `/health` & `/formats` views, XHR progress, session history, `manifest.json` reader, Dark/Light toggle |
| B1 | Done (`33a88d4`) | Server-driven `modes` & `merge_warnings` in `GET /formats`, optional `mode` parameter across endpoints, dynamic `#conversionModeSelect` UI |
| B2 | Done (`8ad17ff`) | Password-protected PDF unlocking (`password` field, 1024-char cap, never logged), contextual `#pdfPasswordRow` UI |
| B3 | Done (`da61351`) | Optional 1-based PDF `page_range` selection on single `/convert`, rejected on non-PDF/batch/merge, `#pageRangeRow` UI |
| B4 | Done (`c03b449`) | JPEG encoder `quality` (10–100, `optimize=True`) + `mode`-derived presets, `#imageQualityRow` slider UI |
| B5 | Done (`c03b449`) | Accessible Move Up / Move Down queue reordering buttons + `rate_limit.py` unit coverage |
| B6 | Done (`921dc87`, `6e3d585`) | Custom output filename (`output_name`) with stem sanitization and preserved server extension |
| B7 | Done (`921dc87`, `6e3d585`) | Allowlisted OCR language selection (`ocr_lang`) via `ContextVar` + contextual selector UI |
| B8 | Done (`ead104b`, `bdbd3f2`) | Optional PDF metadata stripping (`strip_metadata=true`) across `/convert`, `/convert-batch`, `/merge` + checkbox UI |
| B9 | Done (`ead104b`, `bdbd3f2`) | Optional proportional image resize (`max_dim` 100–4096 px, `Image.Resampling.LANCZOS`) + numeric input UI |
| B10 | Done (`61f1d27`, `3aa61c4`) | Optional clockwise PDF rotation (`rotate=90|180|270`) across `/convert`, `/convert-batch`, `/merge` + selector UI |
| B11 | Done (`61f1d27`) | Removed duplicate filename sanitization call in `/convert` and consolidated B1–B12 feature flags in `/formats` |
| B12 | Done (`da61351`) | Thread-safe font registration with `threading.Lock` and `_FONT_CACHE` in `backend/converters/text.py` |
| C1 | Done (`943d636`, `6d087c5`) | Added `mode`, `quality`, `ocr_lang` to `_EVENT_KEYS` (`observability.py`) and forwarded via `_OPTIONAL_LOG_CTX_KEYS` (`app.py`) |
| C2 | Done (`943d636`, `6d087c5`) | Added `backend/tests/test_contracts.py` (log-key parity, `finalize_response_and_log` forwarding, sensitive-key exclusion, error-doc & `.env.example` parity) |
| C3 | Done (`943d636`) | Added `backend/.env.example`, `docker-compose.yml`, and `render.yaml` |
| C4 | Done (`6d087c5`) | Added `max_dim`, `strip_metadata`, and `rotate` telemetry across `/convert`, `/convert-batch`, `/merge` + `test_telemetry_c4.py` |
| C5 | Done | Bundled `redis==7.4.1` (compatible with `limits==5.8.0` `<8.0.0`), added optional `profiles: ["redis"]` service to `docker-compose.yml` |
| C6 | Done (`460569b`) | Pinned `backend/Dockerfile` to `python:3.11-slim-bookworm@sha256:239247b4474bd06f64928957080b8b3f0e6b889288c1d1c9cbe77ad489628254` |
| C7 | Done | Replaced yanked `pypdfium2==4.30.1` (`crbug.com/387277993`) with non-yanked `pypdfium2==4.30.0` (deferred `5.16.1` major bump for dedicated container check); confirmed `pillow==13.0.0` remains latest release |
| C8 | Done (`4ecdf4f`) | Added exempt `GET /ready` probe checking enabled engines (`soffice`, `tesseract`, `pdf2docx`) without leaking paths/versions |
| C9 | Done | Synced `docs/DESIGN.md` Sections 1, 3, and 4 with current architecture, 36-route matrix, and A1–C17 status |
| C10 | Done | Synced `README.md` and `CONTRIBUTING.md` with `/ready`, B1–B10 params, `.env.example`, `docker-compose.yml`, `render.yaml`, and Redis profile |
| C11 | Done | Added official GNU AGPL-3.0 `LICENSE` matching `pdf2docx==0.5.8` / `PyMuPDF` to preserve full `PDF → DOCX` fidelity; updated `README.md` licensing section |
| C12 | Done | Expanded edge-branch tests for `office.py` (99%, `4ecdf4f`), `validators.py` (97%, `460569b`), and `text.py` (`test_text_coverage.py`) |
| C13 | Done | Added `select:focus-visible`, `.output-name-input.input-error`, `aria-invalid` error helpers, and `aria-pressed` sync on `.matrix-filter-chip` buttons |
| C14 | Done | Added pre-flight client validation in `frontend/app.js` for 0-byte files, PDF `page_range` syntax, alphanumeric `output_name`, and `max_dim` bounds + E2E test #11 |
| C15 | Done | Added `test_security_c15.py` verifying XMP + Info PDF metadata stripping and `X-Request-ID` / sanitized envelopes on `429`, `500`, `503`, and `504` |
| C16 | Done (`09252e2`) | Added `docker compose config -q` to `ci.yml` and expanded `test_integration_live.py` with `/ready` and B3–B10 container checks |
| C17 | Done | Captured live `docs/screenshots/{desktop-dark,desktop-light,mobile}.png` via Playwright, replaced `README.md` placeholders, cleaned local artifacts, and tagged `v1.0.0` on `9e22576` (all 4 CI jobs green) |

## 5. Known Constraints & Open Questions

- **Post-v1.0.0 Dependabot sync (2027-01-01):** Upgraded `actions/checkout@v7`, `actions/setup-python@v7`, `actions/setup-node@v7`, `pytest-cov==7.1.0`, `reportlab==5.2.0`, `pypdfium2==5.16.1`, `gunicorn==27.0.1`, and `python:3.15-slim-bookworm` (`3.15.3` in CI).
- Local machine has Python 3.14.7 without `soffice`, `tesseract`, `gs`, or a running Docker daemon; LibreOffice/Tesseract/Docker integration tests run in GitHub Actions CI.
- Live Render backend URL confirmed as `https://file-interconverter-api-v2.onrender.com` (`/health` and `/ready` verified `200`). Repository licensed under **AGPL-3.0** (`LICENSE`).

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
| `FORBIDDEN` | `403` | Invalid or missing job ownership token. |
| `JOB_EXPIRED` | `410` | Completed job artifact expired and was removed. |
| `QUEUE_DISABLED` | `503` | Async endpoints called while `QUEUE_MODE=off`. |
| `INTERNAL_ERROR` | `500` | Unhandled server error or unrecognized internal error code |
