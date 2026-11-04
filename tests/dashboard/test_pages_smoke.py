"""Dashboard smoke tests: every mandatory page loads without an uncaught exception.
Requires the API to be running (API_BASE_URL); skipped otherwise."""
import os
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
PAGES = [ROOT / "frontend" / "dashboard.py"] + sorted((ROOT / "frontend" / "pages").glob("*.py"))
BASE = os.environ.get("API_BASE_URL", "http://localhost:8000")


def _api_up() -> bool:
    try:
        return httpx.get(f"{BASE}/", timeout=3).status_code == 200
    except Exception:
        return False


def test_twelve_pages_present():
    assert len(PAGES) == 12


@pytest.mark.skipif(not _api_up(), reason="API not running")
@pytest.mark.parametrize("page", PAGES, ids=[p.stem for p in PAGES])
def test_page_loads(page):
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(page), default_timeout=120)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
