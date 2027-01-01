# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `heic`/`heif` (`pillow-heif==1.9.0` optional), `jpg_2000=True`, `freetype2=True`. Not available in current build: `webp_anim`, `webp_mux`, `raqm`, `lcms`.

## Verified Metrics (Latest)
- `ruff check backend`: passed
- `ruff format --check backend`: passed
- `pytest -m unit --cov=.`: 240 passed, 90.30% total coverage (1 third-party warning: `fitz` deprecation inside `pdf2docx`)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 12 passed (11.0s)
- PDF render -> ZIP benchmark (15 synthetic pages, scale=2.0, 298,072 bytes PDF, 5,098,177 bytes ZIP):
  - Eager: 484.2 ms, `peak_wset` 230.70 MB, `py_peak` 7.10 MB
  - Lazy + spooled ZIP: 488.9 ms, `peak_wset` 134.59 MB (-41.7% OS peak RSS), `py_peak` 12.65 MB

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [x] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 15%)
- [x] Phase 3 — Backend architecture (Weight: 10% | Progress: 10%)
- [x] Phase 4 — New conversion features (Weight: 20% | Progress: 20%)
- [ ] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 0%)
- [ ] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 0%)
- [ ] Phase 7 — Resource optimisation (Weight: 5% | Progress: 0%)
- [ ] Phase 8 — UI/UX improvements (Weight: 10% | Progress: 0%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 50%** (4/10 phases complete)

## Phase 2 & 3 Verified Changes
- Phase 2 (`9af6ffa`): unique collision-free filenames, lazy PDF rendering + pixel budgets (`-41.7%` OS peak RSS), guaranteed `Pdf2DocxConverter.close()`, `auto`/`editable`/`layout` modes + structured warnings & frontend display, ICC/DPI fidelity.
- Phase 3 (`8172cd4`): slim `app.py` factory (`create_app()`), Flask Blueprints (`routes/`), modular `services/`, and `extensions.py` (`RuntimeHooks`).

## Phase 4 Verified Changes
1. **PDF tools (`backend/converters/pdf.py`, `backend/routes/pdf_tools.py`)**: `/pdf/compress` (`low`/`balanced`/`high`, quality override, size headers, no-reduction warning, searchable text preserved), `/pdf/split` (`each`/`range`/`every_n`, ZIP + `manifest.json`), `/pdf/info` (dimensions, rotation, PNG thumbnails), `/pdf/organize` (reorder, independent rotate on duplicates, remove/duplicate without mutating original).
2. **Spreadsheet conversions (`backend/converters/spreadsheet.py`, `/spreadsheet/sheets`)**: XLSX<->CSV (multi-sheet ZIP, sheet selector, delimiter sniff/override, formula neutralization, uncached formula warning, `formula_mode`), XLSX<->JSON, CSV->XLSX (leading zeros, ISO dates, numeric types), XLSX/CSV->PDF with row/col truncation warnings and resource caps.
3. **Modern image codecs (`backend/converters/image.py`)**: WebP, AVIF, BMP, TIFF (multi-page TIFF + frame cap + LZW), and dynamically detected HEIC/HEIF (`requirements-optional.txt`), alpha/ICC/DPI/EXIF preservation, mode-I normalization without `ImageMath`.
4. **Markdown & safe offline HTML (`backend/converters/markup.py`)**: TXT->MD, MD->HTML (CSP, `html=False`), MD->PDF, MD->DOCX, DOCX->MD, HTML->PDF (strict offline allowlist parser stripping script/style/iframe/svg/embed).
5. **OCR improvements (`backend/converters/ocr.py`, `backend/Dockerfile`)**: searchable PDF (`pdf->pdf` and `image->pdf` in `ocr` mode), Pillow preprocessing, Tesseract OSD auto-orientation, cached installed language-pack warnings, Dockerfile updated with `tesseract-ocr-hin` and `tesseract-ocr-osd`.
6. **Dispatch registry (`backend/converters/registry.py`)**: expanded dynamically from 36 core pairs to 162 verified pathways (with `heic`/`heif` gated by runtime availability).
