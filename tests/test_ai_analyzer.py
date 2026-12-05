"""Tests for plain-language AI triage, banned-word filtering, and tall screenshot splitting."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from PIL import Image

from app.ai_analyzer import analyze_with_ai, split_tall_screenshot
from app.models import (
    AITriageBatchResponse,
    AITriageEntry,
    AIVisualDefect,
    AIVisualReviewResponse,
    IssueItem,
    PageInventory,
    find_banned_plain_words,
)


def _sample_issue() -> IssueItem:
    return IssueItem(
        issue_id="ISS-001",
        bucket="main",
        title='Link "View Rate Card" opens a missing page (404)',
        category="Functional",
        severity="High",
        severity_reason="Visitors hit an error page.",
        what_is_wrong='Clicking "View Rate Card" leads to a broken page (404).',
        why_it_matters="Visitors cannot view the pricing page.",
        where_on_page="middle of the page",
        steps_to_check=["Open http://127.0.0.1:8001/services in Chrome.", 'Click the "View Rate Card" link.'],
        what_should_happen='Clicking "View Rate Card" should open a working page.',
        what_actually_happens="The page shows a 404 error.",
        how_to_fix='Update "View Rate Card" to point to the working page.',
        explanation='Clicking "View Rate Card" leads to a broken page (404).',
        user_impact="Visitors cannot view the pricing page.",
        suggested_fix='Update "View Rate Card" to point to the working page.',
        page_url="http://127.0.0.1:8001/services",
        affected_pages=["http://127.0.0.1:8001/services"],
        screen_size="1440x900",
        affected_screen_sizes=["1440x900"],
        affected_screen_labels=["desktop screen (1440 px wide)"],
        selector="a[href='/pricing-legacy']",
        observed_value="HTTP 404",
    )


def test_banned_word_detector():
    assert find_banned_plain_words("The navVisible=False on mobile viewport DOM element") == [
        "dom",
        "element",
        "navvisible",
        "viewport",
    ]
    assert find_banned_plain_words("Menu does not open on a phone screen (375 px wide).") == []


def test_split_tall_screenshot(tmp_path: Path):
    tall_img = tmp_path / "tall.png"
    Image.new("RGB", (375, 3200), color=(240, 240, 240)).save(tall_img)
    slices = split_tall_screenshot(tall_img, max_slice_height=1600, overlap=120)
    assert len(slices) == 3

    short_img = tmp_path / "short.png"
    Image.new("RGB", (1440, 900), color=(255, 255, 255)).save(short_img)
    assert len(split_tall_screenshot(short_img)) == 1


@pytest.mark.asyncio
async def test_ai_fallback_when_disabled_or_missing_key(tmp_path: Path, monkeypatch):
    iss = _sample_issue()
    updated, status, notice, _ = await analyze_with_ai([iss], [], tmp_path, ai_enabled=False)
    assert status == "disabled"
    assert "disabled" in notice.lower()
    assert not updated[0].ai_triaged

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with patch("app.ai_analyzer.get_gemini_api_key", return_value=None):
        updated2, status2, notice2, _ = await analyze_with_ai([_sample_issue()], [], tmp_path, ai_enabled=True)
    assert status2 == "unavailable"
    assert "AI unavailable" in notice2
    assert "Rule-based" in updated2[0].severity_reason


@pytest.mark.asyncio
async def test_ai_triage_rejects_banned_words_and_filters_visual(tmp_path: Path):
    ss_dir = tmp_path / "screenshots"
    ss_dir.mkdir(parents=True)
    ss_file = ss_dir / "home_1440x900.png"
    Image.new("RGB", (1440, 900), color=(250, 250, 250)).save(ss_file)

    iss = _sample_issue()
    page = PageInventory(url="http://127.0.0.1:8001/services", screenshots={"1440x900": "screenshots/home_1440x900.png"})

    # Banned word "viewport" in AI rewrite must cause rejection of that rewrite
    bad_triage = AITriageBatchResponse(
        items=[
            AITriageEntry(
                group_key="ISS-001",
                title="Broken link on desktop viewport",
                category="Functional",
                severity="High",
                severity_reason="Link broken.",
                what_is_wrong="The DOM element link fails.",
                why_it_matters="Visitors get stuck.",
                steps_to_check=["Open page.", "Click link."],
                what_should_happen="Opens page.",
                what_actually_happens="Shows 404.",
                how_to_fix="Fix link.",
                confidence=0.95,
            )
        ]
    )
    visual_resp = AIVisualReviewResponse(
        defects=[
            AIVisualDefect(
                screen_size="1440x900",
                region="top of the page",
                target_text="Services",
                title="Button text blends into background",
                category="Visual",
                severity="Low",
                severity_reason="Minor visual contrast issue.",
                what_is_wrong="The secondary button text is slightly faint against the background.",
                why_it_matters="Some visitors may need extra effort to read the button label.",
                what_should_happen="Button text should have clear contrast.",
                what_actually_happens="Button label looks washed out.",
                how_to_fix="Darken the button text color.",
                confidence=0.85,
            ),
            AIVisualDefect(
                screen_size="1440x900",
                region="bottom of page",
                target_text="Footer",
                title="Low confidence spacing note",
                category="Visual",
                severity="Low",
                severity_reason="Low confidence.",
                what_is_wrong="Spacing looks slightly uneven.",
                why_it_matters="Minor polish.",
                what_should_happen="Even spacing.",
                what_actually_happens="Slightly tight.",
                how_to_fix="Add margin.",
                confidence=0.45,
            ),
        ]
    )

    with patch("app.ai_analyzer.get_gemini_api_key", return_value="dummy-test-key"), patch(
        "app.ai_analyzer._call_gemini_structured",
        new=AsyncMock(side_effect=[(bad_triage, "gemini-4-hydrogen"), (visual_resp, "gemini-4-hydrogen")]),
    ):
        result, status, _, rej = await analyze_with_ai([iss], [page], tmp_path, ai_enabled=True, browser=None)

    assert status == "enabled"
    assert rej == 1
    assert result[0].ai_triaged is False  # rejected because of banned words ("viewport", "DOM", "element")
    assert len(result) == 2
    assert result[1].badge == "AI-detected, needs review"
