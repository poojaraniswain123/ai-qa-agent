# SiteSentinel QA — AI-Powered Visual Website Testing Agent

SiteSentinel QA is an automated website inspection, functional testing, responsive layout auditing, and reporting platform built with **FastAPI**, **Playwright (Chromium)**, and **Google Gemini (`google-genai`)**.

It accepts any website URL, crawls same-origin pages, runs deterministic functional and multi-viewport visual checks, captures red-outlined screenshot evidence, enriches findings and visual reviews with Gemini structured output, and generates standalone **HTML**, **PDF**, and **JSON** QA reports.

---

## Features

- **Same-Origin Playwright Crawler (`app/crawler.py`)**: Bounded BFS (`max_pages=8`, `max_depth=2` by default), URL deduplication, lazy-load scrolling, console/runtime & failed network capture, and full-page screenshots across `1440×900` (desktop), `768×1024` (tablet), and `375×812` (mobile).
- **Deterministic Testing Engine & Fresh-Context Verification (`app/tester.py`)**:
  - **Candidate Reproduction**: Every candidate failure is re-tested in a brand-new browser context; unverified or flaky candidates that do not reproduce are rejected and counted transparently.
  - **User-Simulated Mobile Menus**: When navigation links collapse on phone/tablet widths, SiteSentinel taps the visible menu button like a visitor and only reports a bug if no usable menu opens.
  - **Intentional Design & Bot-Protection Awareness**: Automatically dismisses cookie/consent banners, scrolls for lazy content, ignores carousels, drawers, hidden responsive duplicates, and third-party widgets, and treats HTTP `401`/`403`/`429` or temporary timeouts as `skipped` (`unverified`), never false bugs.
  - **Links, Images, Buttons, Forms & Layout**: `HEAD` with `GET` fallback; broken visible images (`naturalWidth === 0`) and missing alt text; fresh-state safe button clicks; required/email/submission form checks; horizontal overflow, overlapping blocks, and cut-off text.
  - **Labeled Red-Box & Before/After Evidence**: Draws red boxes with plain labels on evidence screenshots (plus before/after images for clicks and forms) and merges repeated findings by root cause across pages and screen sizes.
- **Plain-Language AI Analysis & Fallback (`app/ai_analyzer.py`)**:
  - Uses `google-genai` SDK (`GEMINI_MODEL`, default `gemini-4-hydrogen`) with Pydantic structured outputs and a strict banned-word validator so issue cards contain plain, non-technical wording (`What is wrong`, `Why it matters`, `Where`, `How to check it yourself`, `What should happen`, `What actually happens`, `How to fix it`).
  - Technical details (`selector`, `observed_value`, `HTTP status`, `console error`) are placed inside a collapsed **Technical details for developers** section, and minor items (`missing alt text`, `small tap targets`, `script/file logs`) go in a collapsed **Minor observations** section.
  - AI visual observations are verified on a second focused browser screenshot (`AI-detected, needs review`) and dropped if unconfirmed; falls back cleanly to plain-language rule-based output when AI is unavailable.
- **Truthful Scoring & Standalone Reports (`app/scorer.py`, `app/reporter.py`)**:
  - Strict invariant: `passed + failed + skipped == total`, derived solely from code checks.
  - Transparent Health Score formula displayed in the UI and reports.
  - Exports standalone HTML (with base64-embedded screenshots and auto-escaped untrusted content), A4 PDF (via headless Chromium), and JSON.

---

## Architecture

```mermaid
flowchart LR
    U[Target URL + Options] --> C[Same-Origin Crawler]
    C --> I[DOM & Telemetry Inspector]
    I --> T[Deterministic Testing Engine]
    T --> E[Red-Outline Evidence + Deduplication]
    E --> A[Gemini AI Triage & Visual Review]
    A --> S[Deterministic Scorer]
    S --> R[Dashboard + HTML / PDF / JSON Reports]
```

---

## Quick Start (One Command)

### 1. Configure Environment (Optional for Live AI)
```bash
cp .env.example .env
# Edit .env and set GEMINI_API_KEY=<your_key>
```
If `.env` is omitted or `GEMINI_API_KEY` is unset, SiteSentinel QA still runs all deterministic checks and finishes reports with rule-based explanations.

### 2. Start Both SiteSentinel QA and the Demo Site

**Windows:**
```bat
run.bat
```

**macOS / Linux:**
```bash
chmod +x run.sh
./run.sh
```

The single command automatically creates `.venv` if needed, installs dependencies and Playwright Chromium, and starts:
- **SiteSentinel QA Dashboard**: `http://127.0.0.1:8000`
- **Vanguard Digital Demo Agency Site**: `http://127.0.0.1:8001`

### Manual Clean Setup & Test Commands
```bash
python -m venv .venv
# Windows: .venv\Scripts\pip install -r requirements.txt && .venv\Scripts\playwright install chromium
# Linux/macOS: .venv/bin/pip install -r requirements.txt && .venv/bin/playwright install chromium
pytest -v
```

---

## Dashboard Screenshots & Sample Report

- **Sample Standalone HTML Report**: [docs/sample_report.html](docs/sample_report.html)

### Dashboard Start Screen
![SiteSentinel QA Start Screen](docs/dashboard_home.png)

### Audit Results, Severity Breakdown & Evidence
![SiteSentinel QA Results](docs/dashboard_results.png)

### Dark Mode & Mobile Responsive View
![SiteSentinel QA Dark Mode](docs/dashboard_dark.png)
![SiteSentinel QA Mobile](docs/dashboard_mobile.png)

---

## Engineering Decisions & Limitations

### Key Design Decisions
- **File-Backed Persistence (`runs/<run_id>/`)**: Every run stores `progress.json`, `report.json`, `report.html`, `report.pdf`, `screenshots/`, and `evidence/` without requiring a database server.
- **Zero Frontend Build Step**: Plain HTML, CSS, and vanilla JS served by FastAPI keep deployment simple and deterministic.
- **Untrusted Website Defense**: Website text and attributes are explicitly marked as untrusted data in AI prompts and HTML-escaped via Jinja2 autoescaping and `escapeHtml()` in the dashboard.

### Known Limitations
- **Unauthenticated Scope**: Only publicly reachable same-origin pages are crawled; authenticated portals behind login forms are not traversed.
- **Default Desktop Button Discovery**: Button checks target controls visible in the default desktop state and skip destructive keywords (`delete`, `pay`, `buy`, `logout`, `unsubscribe`).
- **Bounded Multimodal Review**: Visual screenshot review inspects up to 4 pages (desktop and mobile) per run to keep API latency and quota usage predictable.
- **Single-Page / Canvas Heavy Apps**: Canvas/WebGL-rendered interfaces expose fewer semantic DOM hooks than standard HTML applications.
