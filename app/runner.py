"""Orchestrator for SiteSentinel QA pipeline: crawl -> test -> verify -> AI triage -> score -> reports."""

from __future__ import annotations

import secrets
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import async_playwright

from app.ai_analyzer import analyze_with_ai
from app.config import RUNS_DIR, is_localhost_url
from app.crawler import crawl_site, is_valid_http_url, normalize_url
from app.models import CheckTotals, HealthScore, RunOptions, RunProgress, RunReport
from app.reporter import generate_all_reports
from app.scorer import compute_health_score, compute_severity_counts, compute_totals
from app.tester import merge_failed_checks_into_issues, run_testing_engine

PROGRESS_STORE: dict[str, RunProgress] = {}


def _utc_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def generate_run_id() -> str:
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    return f"run_{ts}_{secrets.token_hex(3)}"


def _save_progress(run_dir: Path, prog: RunProgress) -> None:
    PROGRESS_STORE[prog.run_id] = prog
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "progress.json").write_text(prog.model_dump_json(indent=2), encoding="utf-8")


def get_run_progress(run_id: str) -> RunProgress | None:
    if run_id in PROGRESS_STORE:
        return PROGRESS_STORE[run_id]
    pfile = RUNS_DIR / run_id / "progress.json"
    if pfile.exists():
        return RunProgress.model_validate_json(pfile.read_text(encoding="utf-8"))
    return None


def get_run_report(run_id: str) -> RunReport | None:
    rfile = RUNS_DIR / run_id / "report.json"
    if rfile.exists():
        return RunReport.model_validate_json(rfile.read_text(encoding="utf-8"))
    return None


def _default_limitations(allow_form_submit: bool) -> list[str]:
    return [
        "All pass, fail, and skipped check counts are produced exclusively by deterministic code checks (passed + failed + skipped = total).",
        "Several failed checks can belong to one merged issue (one root cause = one issue across pages and screen sizes).",
        "Every candidate failure is re-tested in a fresh browser session; unverified candidates that do not reproduce are rejected.",
        "Crawler stays strictly on the same origin and bounds traversal by configured max pages and max depth.",
        "Links blocked by bot protection (401, 403, 429) or temporary timeouts are classified as unverified (skipped), not broken.",
        "Potentially destructive buttons (delete, pay, buy, logout, unsubscribe) are never clicked.",
        f"Form submission with valid dummy data was {'enabled' if allow_form_submit else 'disabled (read-only safety default)'}.",
        "AI-only visual observations are verified against a focused screenshot and carry the 'AI-detected, needs review' badge.",
    ]


async def execute_qa_run(run_id: str, options: RunOptions) -> RunReport:
    """Run the full SiteSentinel QA pipeline and persist outputs under runs/<run_id>/."""
    run_dir = RUNS_DIR / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    started_at = _utc_iso()

    if not is_valid_http_url(options.url):
        raise ValueError("Invalid URL. Please provide an http:// or https:// URL.")

    target_url = normalize_url(options.url)
    allow_form_submit = (
        options.allow_form_submission
        if options.allow_form_submission is not None
        else is_localhost_url(target_url)
    )
    resolved_options = options.model_copy(
        update={"url": target_url, "allow_form_submission": allow_form_submit}
    )

    prog = RunProgress(
        run_id=run_id,
        status="running",
        stage="Launching browser",
        current_page=target_url,
        message="Starting headless Chromium QA session...",
    )
    _save_progress(run_dir, prog)

    async def on_crawl_progress(stage: str, current_page: str, discovered: int, crawled: int, latest_ss: str) -> None:
        prog.stage = stage
        prog.current_page = current_page
        prog.pages_discovered = discovered
        prog.pages_crawled = crawled
        if latest_ss:
            prog.latest_screenshot = latest_ss
        prog.message = f"Inspecting {current_page} ({crawled}/{resolved_options.max_pages} max pages)"
        _save_progress(run_dir, prog)

    async def on_test_progress(stage: str, current_page: str, checks_done: int, latest_ss: str) -> None:
        prog.stage = stage
        prog.current_page = current_page
        prog.checks_completed = checks_done
        if latest_ss:
            prog.latest_screenshot = latest_ss
        prog.message = f"{stage} on {current_page} ({checks_done} checks recorded)"
        _save_progress(run_dir, prog)

    try:
        async with async_playwright() as p:
            headless = resolved_options.slow_mo_ms == 0
            browser = await p.chromium.launch(
                headless=headless,
                slow_mo=resolved_options.slow_mo_ms,
            )
            try:
                pages = await crawl_site(
                    browser=browser,
                    start_url=target_url,
                    run_dir=run_dir,
                    max_pages=resolved_options.max_pages,
                    max_depth=resolved_options.max_depth,
                    on_progress=on_crawl_progress,
                )

                if pages and pages[0].load_error and len(pages) == 1:
                    raise RuntimeError(f"Unable to reach {target_url}: {pages[0].load_error}")

                prog.stage = "Testing & Verifying"
                prog.message = "Running checks and reproducing candidates in fresh browser sessions..."
                _save_progress(run_dir, prog)

                checks, cand_found, cand_verified, cand_rejected, deeper_pass = await run_testing_engine(
                    browser=browser,
                    pages=pages,
                    run_dir=run_dir,
                    allow_form_submission=allow_form_submit,
                    start_url=target_url,
                    max_pages=resolved_options.max_pages,
                    max_depth=resolved_options.max_depth,
                    on_progress=on_test_progress,
                )

                prog.checks_completed = len(checks)
                prog.stage = "Merging & Plain-Language Analysis"
                prog.message = "Merging root causes and rewriting findings in plain language..."
                _save_progress(run_dir, prog)

                issues = merge_failed_checks_into_issues(checks)
                issues, ai_status, ai_notice, ai_vis_rejected = await analyze_with_ai(
                    issues=issues,
                    pages=pages,
                    run_dir=run_dir,
                    ai_enabled=resolved_options.ai_enabled,
                    browser=browser,
                )
            finally:
                await browser.close()

        total_rejected = cand_rejected + ai_vis_rejected
        prog.stage = "Scoring & Generating Reports"
        prog.message = "Computing health score and rendering HTML, PDF, and JSON reports..."
        _save_progress(run_dir, prog)

        totals = compute_totals(checks)
        severity_counts = compute_severity_counts(issues)
        health_score = compute_health_score(totals, issues)

        if pages and all(pg.status_code in {401, 403, 429} for pg in pages):
            block_code = pages[0].status_code
            block_msg = f"Target website blocked automated browser access with HTTP {block_code} (bot/WAF protection); blocked pages are marked skipped rather than reported as website bugs."
            ai_notice = f"{block_msg} {ai_notice}".strip()

        report = RunReport(
            run_id=run_id,
            target_url=target_url,
            started_at=started_at,
            completed_at=_utc_iso(),
            status="completed",
            options=resolved_options,
            ai_status=ai_status,  # type: ignore[arg-type]
            ai_notice=ai_notice,
            health_score=health_score,
            totals=totals,
            severity_counts=severity_counts,
            candidates_found=cand_found,
            candidates_verified=cand_verified,
            candidates_rejected=total_rejected,
            deeper_pass_triggered=deeper_pass,
            pages=pages,
            checks=checks,
            issues=issues,
            method_and_limitations=_default_limitations(allow_form_submit),
        )

        await generate_all_reports(report, run_dir)

        prog.status = "completed"
        prog.stage = "Completed"
        prog.checks_completed = totals.total
        prog.message = f"Completed: {totals.passed} passed, {totals.failed} failed, {totals.skipped} skipped."
        _save_progress(run_dir, prog)
        return report

    except Exception as exc:
        err_msg = str(exc)
        prog.status = "failed"
        prog.stage = "Failed"
        prog.message = err_msg
        _save_progress(run_dir, prog)

        fail_report = RunReport(
            run_id=run_id,
            target_url=target_url,
            started_at=started_at,
            completed_at=_utc_iso(),
            status="failed",
            options=resolved_options,
            ai_status="unavailable",
            ai_notice="",
            health_score=HealthScore(
                score=0.0,
                grade="F",
                formula="Run failed before checks completed.",
            ),
            totals=CheckTotals(total=0, passed=0, failed=0, skipped=0),
            error_message=err_msg,
            method_and_limitations=_default_limitations(allow_form_submit),
        )
        (run_dir / "report.json").write_text(fail_report.model_dump_json(indent=2), encoding="utf-8")
        return fail_report
