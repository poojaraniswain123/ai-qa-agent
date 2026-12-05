"""Tests for crawler, fresh-context verification, mobile menus, duplicate merging, and demo site."""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from playwright.async_api import async_playwright

from app.crawler import crawl_site, is_valid_http_url, normalize_url, should_crawl_link
from app.models import CheckResult, find_banned_plain_words
from app.tester import merge_failed_checks_into_issues, run_testing_engine
from demo_site.server import demo_app


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start_uvicorn_server(asgi_app: FastAPI):
    port = _find_free_port()
    config = uvicorn.Config(asgi_app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(30):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    return url, server


@pytest.fixture(scope="module")
def demo_server_url():
    url, server = _start_uvicorn_server(demo_app)
    yield url
    server.should_exit = True


def _build_mobile_menu_app(working_menu: bool, flaky_first_load: bool = False) -> FastAPI:
    test_app = FastAPI()
    state = {"hits": 0}

    @test_app.get("/", response_class=HTMLResponse)
    async def index():
        state["hits"] += 1
        flaky_script = ""
        if flaky_first_load and state["hits"] == 1:
            flaky_script = "<script>console.error('Transient first-load glitch');</script>"
        toggle_script = (
            """
            <script>
              document.getElementById('menu-btn').addEventListener('click', () => {
                document.getElementById('main-nav').classList.toggle('open');
              });
            </script>
            """
            if working_menu
            else ""
        )
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Menu Test</title>
<style>
  body {{ margin:0; font-family: sans-serif; }}
  header {{ display:flex; justify-content:space-between; align-items:center; padding:16px; border-bottom:1px solid #ddd; }}
  #menu-btn {{ display:none; min-height:44px; min-width:44px; }}
  #main-nav a {{ display:inline-block; padding:10px 14px; }}
  @media (max-width: 800px) {{
    #menu-btn {{ display:inline-block; }}
    #main-nav {{ display:none; }}
    #main-nav.open {{ display:flex; flex-direction:column; }}
  }}
</style>
</head>
<body>
  <header>
    <a href="/">Brand</a>
    <button id="menu-btn" type="button" aria-label="Menu">Menu</button>
    <nav id="main-nav">
      <a href="/">Home</a>
      <a href="/work">Work</a>
      <a href="/contact">Contact</a>
    </nav>
  </header>
  <main style="padding:24px;">
    <h1>Reliable Menu Test Page</h1>
    <p>Clean layout content.</p>
  </main>
  {toggle_script}
  {flaky_script}
</body>
</html>"""

    @test_app.get("/work", response_class=HTMLResponse)
    async def work():
        return "<html><body><h1>Work</h1><nav><a href='/'>Home</a></nav></body></html>"

    @test_app.get("/contact", response_class=HTMLResponse)
    async def contact():
        return "<html><body><h1>Contact</h1><nav><a href='/'>Home</a></nav></body></html>"

    return test_app


def test_url_helpers():
    assert normalize_url("HTTP://127.0.0.1:8001/about#team") == "http://127.0.0.1:8001/about"
    assert normalize_url("http://127.0.0.1:8001") == "http://127.0.0.1:8001/"
    assert is_valid_http_url("https://example.com")
    assert not is_valid_http_url("ftp://example.com")
    assert not is_valid_http_url("not-a-url")
    assert should_crawl_link("/about", "http://127.0.0.1:8001/about", "http://127.0.0.1:8001/")
    assert not should_crawl_link("#section", "http://127.0.0.1:8001/#section", "http://127.0.0.1:8001/")
    assert not should_crawl_link("https://other.com", "https://other.com/", "http://127.0.0.1:8001/")


def test_duplicate_and_root_cause_merging():
    checks = [
        CheckResult(
            check_id="link_a",
            check_type="link",
            status="fail",
            page_url="http://example.com/",
            screen_size="1440x900",
            selector="a.nav",
            title='Link "Pricing" opens a missing page (404)',
            observed_value="http://example.com/pricing -> HTTP 404",
            evidence_screenshot="evidence/link_a.png",
            dedupe_key="missing_page:http://example.com/pricing",
            verified=True,
        ),
        CheckResult(
            check_id="link_b",
            check_type="link",
            status="fail",
            page_url="http://example.com/about",
            screen_size="1440x900",
            selector="a.nav",
            title='Link "Pricing" opens a missing page (404)',
            observed_value="http://example.com/pricing -> HTTP 404",
            evidence_screenshot="evidence/link_b.png",
            dedupe_key="missing_page:http://example.com/pricing",
            verified=True,
        ),
        CheckResult(
            check_id="nav_p",
            check_type="navigation",
            status="fail",
            page_url="http://example.com/pricing",
            screen_size="1440x900",
            title="Page does not open (error 404)",
            observed_value="HTTP 404",
            evidence_screenshot="screenshots/p.png",
            dedupe_key="missing_page:http://example.com/pricing",
            verified=True,
        ),
        CheckResult(
            check_id="img_1",
            check_type="image",
            status="fail",
            page_url="http://example.com/",
            screen_size="1440x900",
            title="Image fails to load on the page",
            evidence_screenshot="evidence/img_1.png",
            dedupe_key="broken_image:http://example.com/missing.png",
            verified=True,
        ),
        CheckResult(
            check_id="net_1",
            check_type="network",
            status="fail",
            page_url="http://example.com/",
            screen_size="1440x900",
            title="Page requested a missing file while loading",
            dedupe_key="net_err:http://example.com/missing.png",
            verified=True,
        ),
    ]
    merged = merge_failed_checks_into_issues(checks)
    assert len(merged) == 2
    assert merged[0].occurrences == 3
    assert set(merged[0].affected_pages) == {"http://example.com/", "http://example.com/about", "http://example.com/pricing"}
    assert merged[1].occurrences == 2


@pytest.mark.asyncio
async def test_working_mobile_menu_produces_no_issue_and_rejects_flaky(tmp_path: Path):
    url, server = _start_uvicorn_server(_build_mobile_menu_app(working_menu=True, flaky_first_load=True))
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                pages = await crawl_site(browser, url, tmp_path, max_pages=3, max_depth=1)
                checks, cand_found, _cand_ver, cand_rej, _ = await run_testing_engine(
                    browser, pages, tmp_path, allow_form_submission=False, start_url=url
                )
                issues = merge_failed_checks_into_issues(checks)
                menu_fails = [i for i in issues if "menu" in i.title.lower()]
                assert menu_fails == [], f"Working mobile menu falsely flagged: {menu_fails}"
                # The transient console error from hit #1 should be rejected on fresh retry
                assert cand_rej >= 1 or cand_found == 0
            finally:
                await browser.close()
    finally:
        server.should_exit = True


@pytest.mark.asyncio
async def test_broken_mobile_menu_is_verified_with_before_after(tmp_path: Path):
    url, server = _start_uvicorn_server(_build_mobile_menu_app(working_menu=False))
    try:
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                pages = await crawl_site(browser, url, tmp_path, max_pages=3, max_depth=1)
                checks, _cf, cv, _cr, _ = await run_testing_engine(
                    browser, pages, tmp_path, allow_form_submission=False, start_url=url
                )
                issues = merge_failed_checks_into_issues(checks)
                menu_issues = [i for i in issues if "menu" in i.title.lower()]
                assert len(menu_issues) >= 1
                assert cv >= 1
                mi = menu_issues[0]
                assert mi.before_screenshot_path and (tmp_path / mi.before_screenshot_path).exists()
                assert mi.after_screenshot_path and (tmp_path / mi.after_screenshot_path).exists()
                assert any("Ctrl+Shift+M" in s for s in mi.steps_to_check)
            finally:
                await browser.close()
    finally:
        server.should_exit = True


@pytest.mark.asyncio
async def test_crawl_and_test_demo_site_verified_plain_cards(tmp_path: Path, demo_server_url: str):
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            pages = await crawl_site(browser, demo_server_url, tmp_path, max_pages=8, max_depth=2)
            checks, _cf, cv, _cr, _ = await run_testing_engine(
                browser, pages, tmp_path, allow_form_submission=True, start_url=demo_server_url
            )
            issues = merge_failed_checks_into_issues(checks)
            main_issues = [i for i in issues if i.bucket == "main"]
            assert len(main_issues) >= 4, f"Expected >=4 verified main issues, got {len(main_issues)}"
            assert cv >= len(main_issues)

            for iss in issues:
                assert iss.screenshot_path, f"Missing screenshot for {iss.title}"
                assert (tmp_path / iss.screenshot_path).exists(), f"Screenshot missing on disk: {iss.screenshot_path}"
                assert iss.steps_to_check, f"Missing steps for {iss.title}"
                assert iss.where_on_page, f"Missing where_on_page for {iss.title}"
                for field in (
                    iss.title,
                    iss.what_is_wrong,
                    iss.why_it_matters,
                    iss.where_on_page,
                    iss.what_should_happen,
                    iss.what_actually_happens,
                    iss.how_to_fix,
                    *iss.steps_to_check,
                ):
                    assert find_banned_plain_words(field) == [], f"Banned technical word in '{field}'"

            # Verify clean /about page has ZERO failed checks!
            about_url = f"{demo_server_url}/about"
            about_fails = [c for c in checks if c.page_url == about_url and c.status == "fail"]
            assert about_fails == [], f"Unexpected failures on clean /about page: {about_fails}"
        finally:
            await browser.close()
