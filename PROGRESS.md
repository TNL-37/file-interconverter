# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `jpg_2000=True`, `freetype2=True`. Not available in current build: `heic`/`heif`, `webp_anim`, `webp_mux`, `raqm`, `lcms`.

## Verified Metrics (Latest)
- `ruff check backend`: passed
- `ruff format --check backend`: passed
- `pytest -m unit --cov=.`: 233 passed, 94.84% total coverage (1 third-party warning: `fitz` deprecation inside `pdf2docx`)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 12 passed (11.0s)
- PDF render -> ZIP benchmark (15 synthetic pages, scale=2.0, 298,072 bytes PDF, 5,098,177 bytes ZIP):
  - Eager: 484.2 ms, `peak_wset` 230.70 MB, `py_peak` 7.10 MB
  - Lazy + spooled ZIP: 488.9 ms, `peak_wset` 134.59 MB (-41.7% OS peak RSS), `py_peak` 12.65 MB

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [x] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 15%)
- [x] Phase 3 — Backend architecture (Weight: 10% | Progress: 10%)
- [ ] Phase 4 — New conversion features (Weight: 20% | Progress: 0%)
- [ ] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 0%)
- [ ] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 0%)
- [ ] Phase 7 — Resource optimisation (Weight: 5% | Progress: 0%)
- [ ] Phase 8 — UI/UX improvements (Weight: 10% | Progress: 0%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 30%** (3/10 phases complete)

## Phase 2 Verified Changes
- Committed in `9af6ffa`: unique collision-free filenames, lazy PDF rendering + pixel budgets (`-41.7%` OS peak RSS), guaranteed `Pdf2DocxConverter.close()`, `auto`/`editable`/`layout` modes + structured warnings & frontend display, ICC/DPI fidelity.

## Phase 3 Verified Changes
1. **Application factory & composition root (`backend/app.py`)**: reduced from ~860 lines to <280 lines; added `create_app()` with dynamic `RuntimeHooks` bridge (`backend/extensions.py`) preserving API and test compatibility (including `handle_unexpected_exception`).
2. **Flask Blueprints (`backend/routes/`)**: split into `health.py`, `formats.py`, `convert.py`, `batch.py`, and `merge.py` registered via `register_blueprints()`.
3. **Reusable Service Layer (`backend/services/`)**: extracted `cleanup.py` (managed tempdir/spool/close), `processing.py` (`ConversionOptions`, upload validation, post-processing, download/warning headers), `archive.py` (manifest + spooled batch ZIP), and `conversion.py` (single, merge, readiness, centralized error mapping).
4. **Architecture regression tests (`backend/tests/test_architecture_phase3.py`)**: verified URL map, Blueprint registration, isolated `create_app()`, acyclic subprocess imports for every module, cleanup guarantees, and option/manifest helpers.
