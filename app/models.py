"""Pydantic data models for crawling, verification, plain-language reporting, and AI triage."""

from __future__ import annotations

import re
from typing import Literal
from pydantic import BaseModel, Field, model_validator

CheckStatus = Literal["pass", "fail", "skipped"]
Severity = Literal["Critical", "High", "Medium", "Low"]
Category = Literal["Functional", "Visual", "Responsive", "Accessibility", "Content"]
IssueBucket = Literal["main", "minor"]

BANNED_PLAIN_WORD_RE = re.compile(
    r"\b(landmark|landmarks|viewport|viewports|selector|selectors|dom|element|elements|"
    r"navvisible|h1visible|ctavisible|formvisible|scrollwidth|clientwidth|naturalwidth|boundingbox)\b",
    re.IGNORECASE,
)


def find_banned_plain_words(text: str) -> list[str]:
    """Return any banned technical jargon words present in plain-language prose."""
    return sorted({m.group(0).lower() for m in BANNED_PLAIN_WORD_RE.finditer(text or "")})


class RunOptions(BaseModel):
    url: str
    max_pages: int = Field(default=8, ge=1, le=25)
    max_depth: int = Field(default=2, ge=0, le=4)
    allow_form_submission: bool | None = None
    ai_enabled: bool = True
    slow_mo_ms: int = Field(default=0, ge=0, le=2000)


class LinkItem(BaseModel):
    href: str
    resolved_url: str = ""
    text: str = ""
    selector: str = ""
    is_same_origin: bool = True
    is_visible: bool = True


class ButtonItem(BaseModel):
    text: str = ""
    button_type: str = "button"
    selector: str = ""
    disabled: bool = False
    is_submit: bool = False
    is_visible: bool = True
    in_carousel_or_drawer: bool = False


class FormFieldItem(BaseModel):
    name: str = ""
    field_type: str = "text"
    tag: str = "input"
    required: bool = False
    selector: str = ""
    label: str = ""


class FormItem(BaseModel):
    selector: str = ""
    action: str = ""
    method: str = "get"
    fields: list[FormFieldItem] = Field(default_factory=list)
    submit_selector: str = ""


class ImageItem(BaseModel):
    src: str = ""
    resolved_src: str = ""
    alt: str | None = None
    has_alt_attr: bool = False
    selector: str = ""
    complete: bool = False
    natural_width: int = 0
    natural_height: int = 0
    is_visible: bool = True


class HeadingItem(BaseModel):
    level: int
    text: str = ""
    selector: str = ""


class ConsoleErrorItem(BaseModel):
    type: str = "error"
    text: str = ""
    location: str = ""


class NetworkErrorItem(BaseModel):
    url: str = ""
    method: str = "GET"
    resource_type: str = ""
    status: int | None = None
    failure_text: str = ""


class PageInventory(BaseModel):
    url: str
    final_url: str = ""
    status_code: int | None = None
    title: str = ""
    depth: int = 0
    links: list[LinkItem] = Field(default_factory=list)
    buttons: list[ButtonItem] = Field(default_factory=list)
    forms: list[FormItem] = Field(default_factory=list)
    images: list[ImageItem] = Field(default_factory=list)
    headings: list[HeadingItem] = Field(default_factory=list)
    console_errors: list[ConsoleErrorItem] = Field(default_factory=list)
    network_errors: list[NetworkErrorItem] = Field(default_factory=list)
    screenshots: dict[str, str] = Field(default_factory=dict)
    load_error: str | None = None


class CheckResult(BaseModel):
    check_id: str
    check_type: str
    status: CheckStatus
    page_url: str
    screen_size: str = "1440x900"
    selector: str = ""
    selectors: list[str] = Field(default_factory=list)
    region: str = ""
    where_on_page: str = ""
    title: str
    observed_value: str = ""
    expected_value: str = ""
    http_status: int | None = None
    console_error: str = ""
    rule_severity: Severity = "Medium"
    rule_category: Category = "Functional"
    bucket: IssueBucket = "main"
    what_is_wrong: str = ""
    why_it_matters: str = ""
    what_should_happen: str = ""
    what_actually_happens: str = ""
    how_to_fix: str = ""
    evidence_label: str = ""
    action_trace: list[str] = Field(default_factory=list)
    evidence_screenshot: str = ""
    before_screenshot: str = ""
    after_screenshot: str = ""
    dedupe_key: str = ""
    verified: bool = True
    verify_note: str = ""


class TechnicalDetails(BaseModel):
    selector: str = ""
    observed_value: str = ""
    http_status: int | None = None
    console_error: str = ""


class IssueItem(BaseModel):
    issue_id: str
    source: Literal["code_check", "ai_visual"] = "code_check"
    bucket: IssueBucket = "main"
    badge: str | None = None
    title: str
    category: Category
    severity: Severity
    severity_reason: str = ""
    what_is_wrong: str = ""
    why_it_matters: str = ""
    where_on_page: str = ""
    steps_to_check: list[str] = Field(default_factory=list)
    what_should_happen: str = ""
    what_actually_happens: str = ""
    how_to_fix: str = ""
    # Backwards-compatible aliases kept in sync with plain fields
    explanation: str = ""
    user_impact: str = ""
    suggested_fix: str = ""
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    page_url: str
    affected_pages: list[str] = Field(default_factory=list)
    screen_size: str = "1440x900"
    affected_screen_sizes: list[str] = Field(default_factory=list)
    affected_screen_labels: list[str] = Field(default_factory=list)
    selector: str = ""
    region: str = ""
    observed_value: str = ""
    technical_details: TechnicalDetails = Field(default_factory=TechnicalDetails)
    screenshot_path: str = ""
    before_screenshot_path: str = ""
    after_screenshot_path: str = ""
    occurrences: int = 1
    ai_triaged: bool = False
    action_trace: list[str] = Field(default_factory=list)


class AITriageEntry(BaseModel):
    group_key: str = Field(description="Exact group_key provided in the input batch.")
    title: str = Field(description="Short plain-language title saying what is wrong, without technical jargon.")
    category: Category
    severity: Severity
    severity_reason: str = Field(description="Plain-language reason why this severity fits.")
    what_is_wrong: str = Field(description="1 to 2 short plain sentences with zero banned technical words.")
    why_it_matters: str = Field(description="1 plain sentence on visitor impact.")
    steps_to_check: list[str] = Field(
        description="Plain-language numbered steps strictly rewriting the provided action_trace without adding facts or steps."
    )
    what_should_happen: str = Field(description="1 plain sentence describing expected behavior.")
    what_actually_happens: str = Field(description="1 plain sentence describing observed behavior.")
    how_to_fix: str = Field(description="Plain sentence first, concise and actionable.")
    confidence: float = Field(ge=0.0, le=1.0)


class AITriageBatchResponse(BaseModel):
    items: list[AITriageEntry] = Field(default_factory=list)


class AIVisualDefect(BaseModel):
    screen_size: str
    region: str = Field(description="Plain visible area on page, e.g., top right corner of the header.")
    target_text: str = Field(default="", description="Exact visible text snippet in the defective area to confirm position.")
    title: str
    category: Category
    severity: Severity
    severity_reason: str
    what_is_wrong: str = Field(description="1-2 plain sentences describing only what is visibly broken.")
    why_it_matters: str
    what_should_happen: str
    what_actually_happens: str
    how_to_fix: str
    confidence: float = Field(ge=0.0, le=1.0)


class AIVisualReviewResponse(BaseModel):
    defects: list[AIVisualDefect] = Field(default_factory=list)


class CheckTotals(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0

    @model_validator(mode="after")
    def verify_sum(self) -> "CheckTotals":
        if self.passed + self.failed + self.skipped != self.total:
            raise ValueError("passed + failed + skipped must equal total")
        return self


class HealthScore(BaseModel):
    score: float = Field(ge=0.0, le=100.0)
    grade: str
    formula: str
    breakdown: dict[str, float | int | str] = Field(default_factory=dict)


class RunProgress(BaseModel):
    run_id: str
    status: Literal["queued", "running", "completed", "failed"] = "queued"
    stage: str = "Initializing"
    current_page: str = ""
    pages_discovered: int = 0
    pages_crawled: int = 0
    checks_completed: int = 0
    latest_screenshot: str = ""
    message: str = ""


class RunReport(BaseModel):
    run_id: str
    target_url: str
    started_at: str
    completed_at: str = ""
    status: Literal["running", "completed", "failed"] = "running"
    options: RunOptions
    ai_status: Literal["enabled", "unavailable", "disabled"] = "enabled"
    ai_notice: str = ""
    health_score: HealthScore
    totals: CheckTotals
    severity_counts: dict[Severity, int] = Field(
        default_factory=lambda: {"Critical": 0, "High": 0, "Medium": 0, "Low": 0}
    )
    candidates_found: int = 0
    candidates_verified: int = 0
    candidates_rejected: int = 0
    deeper_pass_triggered: bool = False
    pages: list[PageInventory] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)
    issues: list[IssueItem] = Field(default_factory=list)
    error_message: str | None = None
    method_and_limitations: list[str] = Field(default_factory=list)
