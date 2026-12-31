# Contributing

Thank you for contributing to File Interconverter.

## Prerequisites

- Python `3.11+` (`backend/Dockerfile` and CI run `3.11`)
- Node.js `20+` and `npm`
- Optional for local integration tests: Docker (bundles LibreOffice, Tesseract OCR, and `fonts-lohit-deva`)

## Setup

```bash
# Backend
cd backend
python -m venv venv
pip install -r requirements.txt -r requirements-dev.txt

# Frontend
cd ../frontend
npm ci
npx playwright install chromium
```

## Checks Required Before PR

```bash
# Backend
ruff check backend
ruff format --check backend
cd backend && python -m pytest -m unit --cov=. --cov-report=term-missing --cov-fail-under=80
pip-audit -r backend/requirements.txt --ignore-vuln CVE-2026-137940
pip-audit -r backend/requirements-dev.txt
docker compose config -q

# Frontend
cd frontend
npm run check
npm run test:e2e
```

CI also runs a Docker build + live `pytest -m integration` job against real LibreOffice and Tesseract binaries.

## Adding or Updating a Converter

1. Implement conversion logic inside `backend/converters/` (`image.py`, `office.py`, `pdf.py`, or `text.py`).
2. Register the `(source, target)` entry as a `ConverterSpec` in `backend/converters/registry.py` with accurate `engine`, `lossy`, and `warning` metadata.
3. Add unit tests under `backend/tests/` (mark external-binary tests with `@pytest.mark.integration`).
4. Update the conversion matrix in `README.md` and `docs/DESIGN.md`.
5. If you add an environment variable in `config.py` or `gunicorn.conf.py`, document it in `backend/.env.example` (enforced by `backend/tests/test_contracts.py`).

## Security & Privacy Rules

- Never return raw exception messages or stack traces in HTTP responses; use `backend/errors.py`.
- Never log uploaded filenames, file contents, or secrets; emit structured events with `X-Request-ID`, coarsened `size_bucket`, and `error_type` only.
- Always clean up temporary files/directories in `finally` blocks or `tempfile.TemporaryDirectory()`.
- Keep `frontend/index.html` free of inline `<script>` blocks and `style=` attributes to comply with `frontend/vercel.json` CSP.
- Keep `frontend/config.js` as the single source of truth for `API_BASE_URL` (no hardcoded backend URLs in `frontend/app.js` or `frontend/modules/`).

## Commit Style

Use Conventional Commits with scope when relevant (for example: `feat(A13): ...`, `fix(validators): ...`, `test(integration): ...`).