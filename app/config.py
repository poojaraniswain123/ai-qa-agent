"""Configuration and environment helpers for SiteSentinel QA."""

from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env", override=False)

RUNS_DIR = BASE_DIR / "runs"
STATIC_DIR = Path(__file__).resolve().parent / "static"
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

DEFAULT_MAX_PAGES = 8
DEFAULT_MAX_DEPTH = 2
PAGE_TIMEOUT_MS = 25_000
ACTION_TIMEOUT_MS = 8_000
LINK_HTTP_TIMEOUT_S = 10.0

VIEWPORTS: list[tuple[str, int, int]] = [
    ("desktop", 1440, 900),
    ("tablet", 768, 1024),
    ("mobile", 375, 812),
]

DEMO_SITE_HOST = "127.0.0.1"
DEMO_SITE_PORT = 8001
DEMO_SITE_URL = f"http://{DEMO_SITE_HOST}:{DEMO_SITE_PORT}"

DANGEROUS_ACTION_WORDS = (
    "delete",
    "remove account",
    "pay",
    "buy",
    "purchase",
    "checkout",
    "logout",
    "log out",
    "sign out",
    "unsubscribe",
)


def get_gemini_api_key() -> str | None:
    """Return GEMINI_API_KEY from environment/.env without logging it."""
    load_dotenv(BASE_DIR / ".env", override=False)
    val = os.getenv("GEMINI_API_KEY", "").strip()
    if not val or val == "your_gemini_api_key_here":
        return None
    return val


def get_gemini_model() -> str:
    """Return configured Gemini model name (default: gemini-4-hydrogen)."""
    load_dotenv(BASE_DIR / ".env", override=False)
    return os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"


def is_localhost_url(url: str) -> bool:
    """Return True if URL points to localhost or loopback."""
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}
