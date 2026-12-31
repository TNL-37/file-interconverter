"""Static checks ensuring frontend reads the API URL solely from config.js."""

from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_DIR = REPO_ROOT / "frontend"


def test_index_loads_config_before_app():
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    config_idx = html.find('src="config.js"')
    app_idx = html.find('src="app.js"')
    assert config_idx != -1, "index.html must load config.js"
    assert app_idx != -1, "index.html must load app.js"
    assert config_idx < app_idx, "config.js must load before app.js"


def test_config_defines_app_config_api_base_url():
    config_js = (FRONTEND_DIR / "config.js").read_text(encoding="utf-8")
    assert "window.APP_CONFIG" in config_js
    assert "API_BASE_URL" in config_js
    assert "TODO" not in config_js
    match = re.search(r'API_BASE_URL:\s*"([^"]+)"', config_js)
    assert match is not None, "API_BASE_URL must be a string literal"
    url = match.group(1)
    assert url == "https://file-interconverter-api-v2.onrender.com"
    assert not url.endswith("/")


def test_app_js_uses_only_config_js_and_no_hardcoded_url():
    app_js = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    assert "window.APP_CONFIG" in app_js
    assert "window.API_BASE_URL" not in app_js
    assert "onrender.com" not in app_js
    assert "http://" not in app_js
    assert "https://" not in app_js


def test_app_js_checks_health_and_handles_unreachable_service():
    app_js = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    assert "/health" in app_js
    assert "service unreachable" in app_js.lower()


def test_readme_documents_vercel_api_url_setup():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "frontend/config.js" in readme
    assert "Vercel" in readme
    assert "API_BASE_URL" in readme
