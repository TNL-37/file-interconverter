# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `heic`/`heif` (`pillow-heif==1.9.0` optional), `jpg_2000=True`, `freetype2=True`. Not available in current build: `webp_anim`, `webp_mux`, `raqm`, `lcms`.

## Verified Metrics (Latest)
- `ruff check backend`: passed
- `ruff format --check backend`: 71 files already formatted
- `pytest -m unit --cov=.`: 244 passed, 89.25% total coverage (1 third-party warning: `fitz` deprecation inside `pdf2docx`)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 13 passed
- PDF render -> ZIP benchmark (15 synthetic pages, scale=2.0, 298,072 bytes PDF, 5,098,177 bytes ZIP):
  - Eager: 484.2 ms, `peak_wset` 230.70 MB, `py_peak` 7.10 MB
  - Lazy + spooled ZIP: 488.9 ms, `peak_wset` 134.59 MB (-41.7% OS peak RSS), `py_peak` 12.65 MB

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [x] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 15%)
- [x] Phase 3 — Backend architecture (Weight: 10% | Progress: 10%)
- [x] Phase 4 — New conversion features (Weight: 20% | Progress: 20%)
- [x] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 10%)
- [x] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 10%)
- [ ] Phase 7 — Resource optimisation (Weight: 5% | Progress: 0%)
- [ ] Phase 8 — UI/UX improvements (Weight: 10% | Progress: 0%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 70%** (6/10 phases complete)

## Completed Phases
- Phase 1 (`0dfde01`): Inspection, backup branch, `PROGRESS.md` baseline.
- Phase 2 (`9af6ffa`): Unique collision-free filenames, lazy PDF rendering + pixel budgets (`-41.7%` OS peak RSS), guaranteed `Pdf2DocxConverter.close()`, `auto`/`editable`/`layout` modes + structured warnings & frontend display, ICC/DPI fidelity.
- Phase 3 (`8172cd4`): Slim `app.py` factory (`create_app()`), Flask Blueprints (`routes/`), modular `services/`, and `extensions.py` (`RuntimeHooks`).
- Phase 4 (`82e2396`): PDF tools (`/pdf/compress`, `/pdf/split`, `/pdf/info`, `/pdf/organize`), spreadsheets (XLSX/CSV/JSON/PDF + `/spreadsheet/sheets`), modern images (WebP/AVIF/BMP/TIFF/HEIC/HEIF), Markdown/offline HTML, OCR enhancements (searchable PDF, OSD, preprocess, lang warnings); 162 verified pathways.
- Phase 5: Browser-side local processing mode (`frontend/modules/local-processor.js`, `local-zip.js`, `workers/local-worker.js`, vendored `pdf-lib 1.17.1` MIT) with zero-upload PNG/JPEG/WebP conversion, resizing, compression, PDF merge/split/rotate, Web Worker execution, cancellation, capability detection, resource limits, Object URL cleanup, CSP `worker-src 'self'`, and explicit confirmation before switching to server.
- Phase 6 (`a81e2cc`): Optional async job queue (`backend/jobs/`, `backend/routes/jobs.py`) supporting `QUEUE_MODE=off|local|redis` (RQ), idempotency, constant-time `X-Job-Token` ownership checks, cancellation, bounded concurrency, transient retries, TTL cleanup, and Compose `--profile queue`.
