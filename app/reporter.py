"""Report generator producing standalone HTML (embedded screenshots), PDF, and JSON."""

from __future__ import annotations

import base64
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

from app.config import TEMPLATES_DIR
from app.models import IssueItem, RunReport

SEVERITY_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


def _encode_image_data_uri(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    raw = path.read_bytes()
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{b64}"


def _build_recommendations(issues: list[IssueItem]) -> list[str]:
    recs: list[str] = []
    seen: set[str] = set()
    ordered = sorted(
        [i for i in issues if i.bucket == "main"] or issues,
        key=lambda i: SEVERITY_ORDER.get(i.severity, 9),
    )
    for iss in ordered:
        text = f"[{iss.severity}] {iss.title}: {iss.how_to_fix}"
        if text not in seen:
            seen.add(text)
            recs.append(text)
        if len(recs) >= 10:
            break
    return recs


def render_html_report(report: RunReport, run_dir: Path) -> str:
    """Render standalone HTML report with auto-escaped text and base64-embedded PNG evidence."""
    embedded_images: dict[str, str] = {}
    for iss in report.issues:
        for sp in (iss.screenshot_path, iss.before_screenshot_path, iss.after_screenshot_path):
            if sp and sp not in embedded_images:
                uri = _encode_image_data_uri(run_dir / sp)
                if uri:
                    embedded_images[sp] = uri

    for page in report.pages:
        for rel_ss in page.screenshots.values():
            if rel_ss and rel_ss not in embedded_images:
                uri = _encode_image_data_uri(run_dir / rel_ss)
                if uri:
                    embedded_images[rel_ss] = uri

    main_issues = sorted(
        [i for i in report.issues if i.bucket == "main"],
        key=lambda i: (SEVERITY_ORDER.get(i.severity, 9), i.issue_id),
    )
    minor_issues = sorted(
        [i for i in report.issues if i.bucket == "minor"],
        key=lambda i: (SEVERITY_ORDER.get(i.severity, 9), i.issue_id),
    )

    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    template = env.get_template("report.html")
    return template.render(
        report=report,
        main_issues=main_issues,
        minor_issues=minor_issues,
        embedded_images=embedded_images,
        recommendations=_build_recommendations(main_issues + minor_issues),
    )


async def generate_all_reports(report: RunReport, run_dir: Path) -> dict[str, Path]:
    """Write report.json, standalone report.html, and report.pdf to run_dir."""
    run_dir.mkdir(parents=True, exist_ok=True)

    json_path = run_dir / "report.json"
    json_path.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    html_content = render_html_report(report, run_dir)
    html_path = run_dir / "report.html"
    html_path.write_text(html_content, encoding="utf-8")

    pdf_path = run_dir / "report.pdf"
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(html_content, wait_until="load")
            await page.pdf(
                path=str(pdf_path),
                format="A4",
                print_background=True,
                margin={"top": "14mm", "bottom": "14mm", "left": "12mm", "right": "12mm"},
            )
        finally:
            await browser.close()

    return {"json": json_path, "html": html_path, "pdf": pdf_path}
