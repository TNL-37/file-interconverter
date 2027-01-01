# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `jpg_2000=True`, `freetype2=True`. Not available in current build: `heic`/`heif`, `webp_anim`, `webp_mux`, `raqm`, `lcms`.

## Verified Metrics (Latest)
- `ruff check backend`: passed
- `ruff format --check backend`: 46 files already formatted
- `pytest -m unit --cov=.`: 228 passed, 14 deselected, 94.39% total coverage (1 third-party warning: `fitz` deprecation inside `pdf2docx`)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 12 passed
- PDF render -> ZIP benchmark (15 synthetic pages, scale=2.0, 298,072 bytes PDF, 5,098,177 bytes ZIP):
  - Eager: 484.2 ms, `peak_wset` 230.70 MB, `py_peak` 7.10 MB
  - Lazy + spooled ZIP: 488.9 ms, `peak_wset` 134.59 MB (-41.7% OS peak RSS), `py_peak` 12.65 MB

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [x] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 15%)
- [ ] Phase 3 — Backend architecture (Weight: 10% | Progress: 0%)
- [ ] Phase 4 — New conversion features (Weight: 20% | Progress: 0%)
- [ ] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 0%)
- [ ] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 0%)
- [ ] Phase 7 — Resource optimisation (Weight: 5% | Progress: 0%)
- [ ] Phase 8 — UI/UX improvements (Weight: 10% | Progress: 0%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 20%** (2/10 phases complete)

## Phase 2 Verified Changes
1. **Unique collision-free filenames (`backend/utilities/filenames.py`)**: `unique_filename()` uses `str.casefold()`, NFC Unicode preservation, multi-dot handling, Windows reserved stem guard, reserved `manifest.json`, max stem length, and repeated numeric suffix retries; wired into `/convert-batch` and `pack_images_iter()`.
2. **Lazy PDF rendering & pixel budgets (`backend/converters/pdf.py`, `image.py`, `office.py`, `text.py`, `registry.py`)**: `iter_pdf_pages()` renders sequentially, closes page/bitmap/PIL handles in `finally`, enforces `MAX_RENDERED_PIXELS` and `max_image_pixels`, checks deadlines per page, and streams into `pack_images_iter()` (`SpooledTemporaryFile`), `images_to_docx_iter()`, and `images_to_pptx_iter()`.
3. **Guaranteed `Pdf2DocxConverter.close()` cleanup**: protected with `try/finally` across success, exceptions, missing/empty output, and deadline timeouts (timeouts propagate instead of falling back).
4. **Fallback transparency & explicit modes**: added `auto`, `editable`, and `layout` modes plus structured warnings via `X-Conversion-Warnings`, `X-Conversion-Fallback`, `X-Conversion-Editable`, batch `manifest.json` `warnings` / `warning_count`, and frontend `#runtimeWarnings` + manifest warning pills/notes (never labeling image-only output as editable text).
5. **Conversion fidelity**: preserved ICC profiles and DPI across image resize/EXIF/flatten/save, ensured CMYK safety in Office embedding, and switched OCR fallback to respect configured render scale and close images immediately.
6. **Note**: `fitz` `FutureWarning` originates inside third-party `pdf2docx 0.5.8` and was not suppressed.
