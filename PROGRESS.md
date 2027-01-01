# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `heic`/`heif` (`pillow-heif==1.9.0` optional), `jpg_2000=True`, `freetype2=True`. Not available in current build: `webp_anim`, `webp_mux`, `raqm`, `lcms`.

## Verified Metrics (Latest)
- `ruff check backend`: passed
- `ruff format --check backend`: passed
- `pytest -m unit --cov=.`: 248 passed, 89.12% total coverage (1 third-party warning: `fitz` deprecation inside `pdf2docx`)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 13 passed (12.5s)
- PDF render -> ZIP benchmark (15 synthetic pages, scale=2.0, 298,072 bytes PDF, 5,098,177 bytes ZIP):
  - Eager: 484.2 ms, `peak_wset` 230.70 MB, `py_peak` 7.10 MB
  - Lazy + spooled ZIP: 488.9 ms, `peak_wset` 134.59 MB (-41.7% OS peak RSS), `py_peak` 12.65 MB
- Phase 7 benchmark (`backend/benchmarks/bench_phase7.py`, process `peak_wset` 177.76 MB):
  - `/formats` JSON cache (200 iters): 51.54 ms -> 0.93 ms (55.2x speedup)
  - Batch ZIP streaming (4 files, 15.26 MB input -> 11.49 MB ZIP): buffered 459.35 ms / 23.01 MB vs streamed 428.28 ms / 18.83 MB (-18.2% Python peak)
  - XLSX single-pass XML formula skip (2000x12): double-open 725.13 ms -> optimized 387.68 ms (46.5% faster)

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [x] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 15%)
- [x] Phase 3 — Backend architecture (Weight: 10% | Progress: 10%)
- [x] Phase 4 — New conversion features (Weight: 20% | Progress: 20%)
- [x] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 10%)
- [x] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 10%)
- [x] Phase 7 — Resource optimisation (Weight: 5% | Progress: 5%)
- [ ] Phase 8 — UI/UX improvements (Weight: 10% | Progress: 0%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 75%** (7/10 phases complete)

## Completed Phases
- Phase 1 (`0dfde01`): Inspection, backup branch, `PROGRESS.md` baseline.
- Phase 2 (`9af6ffa`): Unique collision-free filenames, lazy PDF rendering + pixel budgets (`-41.7%` OS peak RSS), guaranteed `Pdf2DocxConverter.close()`, `auto`/`editable`/`layout` modes + structured warnings & frontend display, ICC/DPI fidelity.
- Phase 3 (`8172cd4`): Slim `app.py` factory (`create_app()`), Flask Blueprints (`routes/`), modular `services/`, and `extensions.py` (`RuntimeHooks`).
- Phase 4 (`82e2396`): PDF tools (`/pdf/compress`, `/pdf/split`, `/pdf/info`, `/pdf/organize`), spreadsheets (XLSX/CSV/JSON/PDF + `/spreadsheet/sheets`), modern images (WebP/AVIF/BMP/TIFF/HEIC/HEIF), Markdown/offline HTML, OCR enhancements (searchable PDF, OSD, preprocess, lang warnings); 162 verified pathways.
- Phase 5 (`5a459d8`): Browser-side local processing mode (`local-processor.js`, `local-zip.js`, `local-worker.js`, vendored `pdf-lib 1.17.1` MIT), Web Worker execution, cancellation, capability detection, Object URL cleanup, CSP `worker-src 'self'`, explicit confirmation before server upload.
- Phase 6 (`a81e2cc`): Optional async job queue (`backend/jobs/`, `backend/routes/jobs.py`), `QUEUE_MODE=off|local|redis` (RQ), idempotency, `X-Job-Token` checks, transient retries, TTL cleanup, Compose `--profile queue`.
- Phase 7: Streamed batch ZIP download responses (`build_stream_download_response` + `create_batch_archive_stream`), pre-serialized cached `/formats` JSON (`get_formats_payload_json`, preserving `Cache-Control: no-store` and monkeypatch compatibility), fast streamed XML formula check (`_xlsx_has_formulas`) skipping duplicate `openpyxl` load for value-only sheets, `MAX_SPREADSHEET_CELLS` cap (`250000`), and `backend/benchmarks/bench_phase7.py`.
