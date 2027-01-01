# Upgrade Progress — File Interconverter v2 Platform

Branch: `upgrade/v2-platform` (base: `2978717`)
Environment: Windows NT 10.0.26300.0 (PowerShell 5.1 Desktop), Python 3.14.7 (`backend\venv`), Node.js 24.13.0, npm 11.6.2, Docker CLI 29.10.2 (daemon offline at baseline; host `tesseract` and `soffice` not installed).
Pillow Codec Support (verified): `png`, `jpeg`, `webp` (static), `avif`, `bmp`, `tiff` (`libtiff=True`), `heic`/`heif` (`pillow-heif==1.9.0` optional), `ico` (multi-resolution), `jpg_2000=True`, `freetype2=True`.

## Verified Metrics (Latest)
- `ruff check backend`: passed
- `ruff format --check backend`: 75 files already formatted
- `pytest -m unit --cov=.`: 252 passed, 89.52% total coverage (1 third-party warning: `fitz` deprecation inside `pdf2docx`)
- `frontend npm run check`: passed (`node --check`, `eslint .`, `prettier --check`)
- `frontend npm run test:e2e`: 15 passed (incl. Edit Tools studio + mobile 390x844 overflow/touch checks)
- Active dispatch registry: 189 verified conversion pathways
- PDF render -> ZIP benchmark (15 synthetic pages, scale=2.0): -41.7% OS peak RSS (230.70 MB -> 134.59 MB)
- Phase 7 benchmark: `/formats` cache 55.2x faster, streamed batch ZIP -18.2% Python peak (11.49 MB ZIP), single-pass XLSX scan 46.5% faster

## Weighted Phase Checklist (Total: 100%)
- [x] Phase 1 — Repository inspection and backup (Weight: 5% | Progress: 5%)
- [x] Phase 2 — Critical bug fixes (Weight: 15% | Progress: 15%)
- [x] Phase 3 — Backend architecture (Weight: 10% | Progress: 10%)
- [x] Phase 4 — New conversion features (Weight: 20% | Progress: 20%)
- [x] Phase 5 — Browser-side conversion (Weight: 10% | Progress: 10%)
- [x] Phase 6 — Asynchronous processing (Weight: 10% | Progress: 10%)
- [x] Phase 7 — Resource optimisation (Weight: 5% | Progress: 5%)
- [x] Phase 8 — UI/UX improvements & Edit Tools (Weight: 10% | Progress: 10%)
- [ ] Phase 9 — Testing and benchmarking (Weight: 10% | Progress: 0%)
- [ ] Phase 10 — Documentation and final verification (Weight: 5% | Progress: 0%)

## Overall Verified Completion
- **Total: 85%** (8/10 phases complete)

## Completed Phases
- Phase 1 (`0dfde01`): Inspection, backup branch, `PROGRESS.md` baseline.
- Phase 2 (`9af6ffa`): Collision-free filenames, lazy PDF rendering + pixel budgets, guaranteed cleanup, structured warnings, ICC/DPI fidelity.
- Phase 3 (`8172cd4`): Slim `app.py` factory (`create_app()`), Flask Blueprints, modular `services/`, `extensions.py`.
- Phase 4 (`82e2396`): PDF tools, spreadsheets, modern images, Markdown/offline HTML, OCR enhancements.
- Phase 5 (`5a459d8`): Browser-side local Web Worker mode (`pdf-lib 1.17.1` MIT), zero uploads, CSP `worker-src 'self'`.
- Phase 6 (`a81e2cc`): Optional async job queue (`QUEUE_MODE=off|local|redis` RQ), idempotency, `X-Job-Token`, retries, TTL cleanup.
- Phase 7 (`7381780`): Streamed batch ZIPs, cached `/formats` JSON, single-pass XLSX XML formula check, cell cap, `bench_phase7.py`.
- Phase 8A (`1bab313`): Extended `csv<->json`, `json->pdf/txt`, `txt->html`, `html->txt/md`, `docx->html`, `pptx->md`, `pdf->md`, multi-size `ico` conversions, and `POST /image/edit`.
- Phase 8B: Dedicated **Edit Tools** tab (`Image Studio`: crop presets & X/Y/W/H, resize + aspect lock, rotate, flip, grayscale, quality, strip metadata, Local zero-upload & Server API; `PDF Tools`: compress & split), clean `More…` target dropdown, Matrix search, and smooth one-finger cross-device scrolling (`100dvh`, `overflow-x: clip`, no nested mobile scroll traps, `touch-action: manipulation`, 16px mobile inputs, reduced motion).
