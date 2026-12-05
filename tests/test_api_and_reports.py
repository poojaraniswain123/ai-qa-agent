"""Tests for FastAPI endpoints, XSS escaping in HTML reports, PDF & JSON generation."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from app.models import (
    CheckResult,
    CheckTotals,
    HealthScore,
    IssueItem,
    PageInventory,
    RunOptions,
    RunReport,
    TechnicalDetails,
)
from app.reporter import generate_all_reports, render_html_report


def test_api_health_and_invalid_url():
    with TestClient(app) as client:
        res = client.get("/api/health")
        assert res.status_code == 200
        data = res.json()
        assert data["status"] == "ok"
        assert "demo_url" in data

        bad = client.post("/api/runs", json={"url": "not-a-valid-url"})
        assert bad.status_code == 400


@pytest.mark.asyncio
async def test_reports_escape_untrusted_html_and_generate_pdf(tmp_path: Path):
    ev_dir = tmp_path / "evidence"
    ev_dir.mkdir(parents=True)
    Image.new("RGB", (600, 320), color=(255, 240, 240)).save(ev_dir / "iss1.png")

    xss_payload = "<script>alert('xss')</script>"
    report = RunReport(
        run_id="run_test_001",
        target_url="http://127.0.0.1:8001/",
        started_at="2026-12-04T10:00:00Z",
        completed_at="2026-12-04T10:00:15Z",
        status="completed",
        options=RunOptions(url="http://127.0.0.1:8001/"),
        ai_status="unavailable",
        ai_notice="AI unavailable: test fallback.",
        health_score=HealthScore(
            score=75.0,
            grade="B",
            formula="Test formula",
            breakdown={"executed_checks": 2, "pass_rate_pct": 50.0, "severity_penalty": 5.0},
        ),
        totals=CheckTotals(total=3, passed=1, failed=1, skipped=1),
        severity_counts={"Critical": 0, "High": 1, "Medium": 0, "Low": 0},
        candidates_found=2,
        candidates_verified=1,
        candidates_rejected=1,
        pages=[PageInventory(url="http://127.0.0.1:8001/", status_code=200, title=xss_payload)],
        checks=[
            CheckResult(check_id="c1", check_type="link", status="pass", page_url="http://127.0.0.1:8001/", title="OK"),
            CheckResult(check_id="c2", check_type="button", status="fail", page_url="http://127.0.0.1:8001/", title=xss_payload),
            CheckResult(check_id="c3", check_type="link", status="skipped", page_url="http://127.0.0.1:8001/", title="403"),
        ],
        issues=[
            IssueItem(
                issue_id="ISS-001",
                bucket="main",
                title=f"Dead button {xss_payload}",
                category="Functional",
                severity="High",
                severity_reason="Unresponsive control.",
                what_is_wrong=f"Button fails {xss_payload}",
                why_it_matters="Visitors cannot continue.",
                where_on_page="top of the page",
                steps_to_check=["Open page.", "Click button."],
                what_should_happen="Button responds.",
                what_actually_happens=f"Observed {xss_payload}",
                how_to_fix="Connect button action.",
                explanation=f"Observed {xss_payload}",
                user_impact="Cannot click.",
                suggested_fix="Connect button action.",
                page_url="http://127.0.0.1:8001/",
                affected_pages=["http://127.0.0.1:8001/"],
                screen_size="1440x900",
                affected_screen_sizes=["1440x900"],
                affected_screen_labels=["desktop screen (1440 px wide)"],
                observed_value=xss_payload,
                technical_details=TechnicalDetails(selector="#btn", observed_value=xss_payload),
                screenshot_path="evidence/iss1.png",
            )
        ],
        method_and_limitations=["Deterministic checks only."],
    )

    html = render_html_report(report, tmp_path)
    assert "<script>alert('xss')</script>" not in html
    assert "&lt;script&gt;alert(&#39;xss&#39;)&lt;/script&gt;" in html
    assert "data:image/png;base64," in html
    assert "Rejected as unverified: 1" in html

    paths = await generate_all_reports(report, tmp_path)
    assert paths["html"].exists()
    assert paths["json"].exists()
    assert paths["pdf"].exists()
    assert paths["pdf"].stat().st_size > 1000
