# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `jpg_2000=True`, `freetype2=True`. Not available in current build: `heic`/`heif`, `webp_anim`, `webp_mux`, `raqm`, `lcms`.

## Baseline Metrics (Verified)
- `ruff check backend`: passed
- `ruff format --check backend`: 43 files already formatted
- `pytest -m unit --cov=.`: 221 passed, 14 deselected, 95.40% total coverage (1 warning: `fitz` deprecation)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 11 passed (12.5s)
- `docker info`: daemon not running at baseline

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [ ] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 0%)
- [ ] Phase 3 — Backend architecture (Weight: 10% | Progress: 0%)
- [ ] Phase 4 — New conversion features (Weight: 20% | Progress: 0%)
- [ ] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 0%)
- [ ] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 0%)
- [ ] Phase 7 — Resource optimisation (Weight: 5% | Progress: 0%)
- [ ] Phase 8 — UI/UX improvements (Weight: 10% | Progress: 0%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 5%** (1/10 phases complete)

## Confirmed Bugs & Architectural Issues
1. **Duplicate ZIP filenames in `/convert-batch` (`backend/app.py:650-657`)**: single `if safe_out in used_names:` check without retry loop; case-sensitive (`manifest.json` vs `MANIFEST.JSON`, `Report.pdf` vs `report.pdf`); appending `_{idx}` can collide with an already-existing `report_3.pdf`.
2. **Eager PDF page rendering & missing pixel budget (`backend/converters/pdf.py:24-40`, callers in `registry.py` and `text.py`)**: `render_pdf_pages()` materializes all PIL images into a list without closing intermediate page/bitmap handles, lacks an aggregate rendered-pixel budget, and skips deadline checks between pages.
3. **Unprotected `Pdf2DocxConverter.close()` (`backend/converters/pdf.py:52-54`)**: `cv.close()` is skipped when `cv.convert()` raises, leaking PyMuPDF resources.
4. **Silent `pdf_to_docx` image fallback (`backend/converters/pdf.py:58-65`)**: falls back to rasterized images with no structured API warning, no `manifest.json` warnings, and no frontend notice; fallback also ignores `effective_render_scale()` and lacks explicit `editable`/`layout`/`auto` modes.
5. **Conversion fidelity gaps**: `backend/converters/image.py` drops ICC color profiles and DPI metadata on save; `backend/converters/text.py` OCR fallback uses hardcoded `scale=2.0` without per-page deadline checks or closing rendered images immediately; `images_to_docx` / `images_to_pptx` buffer all images in memory.
6. **Oversized `backend/app.py` (836 lines)**: duplicates option parsing, validation, rotation/metadata post-processing, and error mapping across `/convert`, `/convert-batch`, and `/merge`; lacks Flask Blueprints and reusable `services/` and `utilities/`.
