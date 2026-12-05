"""Deterministic scoring and check-total invariants."""

from __future__ import annotations

from app.models import CheckResult, CheckTotals, HealthScore, IssueItem, Severity

SEVERITY_WEIGHTS: dict[Severity, int] = {
    "Critical": 10,
    "High": 5,
    "Medium": 2,
    "Low": 1,
}


def compute_totals(checks: list[CheckResult]) -> CheckTotals:
    """Compute pass, fail, skipped, and total strictly from deterministic check results."""
    passed = sum(1 for c in checks if c.status == "pass")
    failed = sum(1 for c in checks if c.status == "fail")
    skipped = sum(1 for c in checks if c.status == "skipped")
    total = len(checks)
    return CheckTotals(total=total, passed=passed, failed=failed, skipped=skipped)


def compute_severity_counts(issues: list[IssueItem]) -> dict[Severity, int]:
    """Count deduplicated issues by severity level."""
    counts: dict[Severity, int] = {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
    for iss in issues:
        counts[iss.severity] = counts.get(iss.severity, 0) + 1
    return counts


def compute_health_score(totals: CheckTotals, issues: list[IssueItem]) -> HealthScore:
    """Compute a transparent 0-100 health score combining check pass rate and severity penalties."""
    executed = totals.passed + totals.failed
    if executed == 0:
        return HealthScore(
            score=0.0,
            grade="N/A",
            formula="No checks could be executed (target blocked automated access or skipped all checks).",
            breakdown={
                "executed_checks": 0,
                "pass_rate_pct": 0.0,
                "severity_penalty": 0.0,
                "critical_count": 0,
                "high_count": 0,
                "medium_count": 0,
                "low_count": 0,
            },
        )
    pass_rate = (totals.passed / executed) * 100.0

    counts = compute_severity_counts(issues)
    penalty = 0.0
    for iss in issues:
        weight = float(SEVERITY_WEIGHTS[iss.severity])
        # Unconfirmed AI-only visual findings carry half weight to avoid skewing deterministic score
        if iss.source == "ai_visual":
            weight *= 0.5
        penalty += weight

    severity_component = max(0.0, 100.0 - penalty)
    score = round(max(0.0, min(100.0, 0.55 * pass_rate + 0.45 * severity_component)), 1)

    if score >= 90:
        grade = "A"
    elif score >= 75:
        grade = "B"
    elif score >= 60:
        grade = "C"
    elif score >= 45:
        grade = "D"
    else:
        grade = "F"

    formula = (
        "Health Score = 0.55 × CheckPassRate + 0.45 × max(0, 100 - SeverityPenalty), "
        "where CheckPassRate = passed / (passed + failed) × 100 and "
        "SeverityPenalty = 10×Critical + 5×High + 2×Medium + 1×Low (0.5× weight for AI-only needs-review items)."
    )

    return HealthScore(
        score=score,
        grade=grade,
        formula=formula,
        breakdown={
            "executed_checks": executed,
            "pass_rate_pct": round(pass_rate, 1),
            "severity_penalty": round(penalty, 1),
            "critical_count": counts["Critical"],
            "high_count": counts["High"],
            "medium_count": counts["Medium"],
            "low_count": counts["Low"],
        },
    )
