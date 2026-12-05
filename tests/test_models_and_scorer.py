"""Tests for Pydantic models, totals invariant, and deterministic scoring."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.models import CheckResult, CheckTotals, IssueItem
from app.scorer import compute_health_score, compute_severity_counts, compute_totals


def _mk_check(cid: str, status: str) -> CheckResult:
    return CheckResult(
        check_id=cid,
        check_type="link",
        status=status,  # type: ignore[arg-type]
        page_url="http://127.0.0.1:8001/",
        title=f"Check {cid}",
    )


def _mk_issue(iid: str, sev: str, source: str = "code_check") -> IssueItem:
    return IssueItem(
        issue_id=iid,
        source=source,  # type: ignore[arg-type]
        badge="AI-detected, needs review" if source == "ai_visual" else None,
        title=f"Issue {iid}",
        category="Functional",
        severity=sev,  # type: ignore[arg-type]
        severity_reason="Test reason",
        explanation="Test explanation",
        user_impact="Test impact",
        suggested_fix="Test fix",
        page_url="http://127.0.0.1:8001/",
    )


def test_check_totals_invariant():
    checks = [_mk_check("1", "pass"), _mk_check("2", "fail"), _mk_check("3", "skipped"), _mk_check("4", "pass")]
    totals = compute_totals(checks)
    assert totals.passed == 2
    assert totals.failed == 1
    assert totals.skipped == 1
    assert totals.total == 4
    assert totals.passed + totals.failed + totals.skipped == totals.total

    with pytest.raises(ValidationError):
        CheckTotals(total=5, passed=2, failed=1, skipped=1)


def test_health_score_perfect_and_penalties():
    clean_totals = CheckTotals(total=10, passed=10, failed=0, skipped=0)
    clean_score = compute_health_score(clean_totals, [])
    assert clean_score.score == 100.0
    assert clean_score.grade == "A"

    mixed_totals = CheckTotals(total=12, passed=8, failed=2, skipped=2)
    issues = [_mk_issue("ISS-1", "Critical"), _mk_issue("ISS-2", "High"), _mk_issue("ISS-3", "Low", source="ai_visual")]
    counts = compute_severity_counts(issues)
    assert counts == {"Critical": 1, "High": 1, "Medium": 0, "Low": 1}

    scored = compute_health_score(mixed_totals, issues)
    assert 0.0 <= scored.score < 100.0
    assert scored.breakdown["executed_checks"] == 10
    assert scored.breakdown["severity_penalty"] == 15.5

    all_skipped = CheckTotals(total=2, passed=0, failed=0, skipped=2)
    na_score = compute_health_score(all_skipped, [])
    assert na_score.score == 0.0
    assert na_score.grade == "N/A"
