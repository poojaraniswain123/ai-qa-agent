"""Deterministic QA Testing Engine with fresh-context verification, plain-language cards, and labeled evidence."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Awaitable, Callable

import httpx
from playwright.async_api import Browser, BrowserContext, Page

from app.config import (
    ACTION_TIMEOUT_MS,
    DANGEROUS_ACTION_WORDS,
    LINK_HTTP_TIMEOUT_S,
    PAGE_TIMEOUT_MS,
    VIEWPORTS,
)
from app.crawler import (
    crawl_site,
    dismiss_overlays_and_settle,
    page_slug,
    scroll_for_lazy_content,
)
from app.models import (
    CheckResult,
    IssueItem,
    PageInventory,
    TechnicalDetails,
)

TesterProgressCallback = Callable[[str, str, int, str], Awaitable[None]]

SCREEN_LABELS: dict[str, str] = {
    "1440x900": "desktop screen (1440 px wide)",
    "1280x720": "laptop screen (1280 px wide)",
    "768x1024": "tablet screen (768 px wide)",
    "375x812": "phone screen (375 px wide)",
}


def format_screen_label(screen_size: str) -> str:
    """Convert raw WxH string to plain-language screen description."""
    if screen_size in SCREEN_LABELS:
        return SCREEN_LABELS[screen_size]
    w = screen_size.split("x")[0] if "x" in screen_size else screen_size
    return f"screen ({w} px wide)"


def build_manual_steps(page_url: str, screen_size: str, action_trace: list[str]) -> list[str]:
    """Build concrete numbered steps strictly from recorded browser actions."""
    steps = [f"Open {page_url} in Chrome."]
    if screen_size in {"375x812", "768x1024", "1280x720"}:
        width = screen_size.split("x")[0]
        steps.append(
            f"Press F12, then press Ctrl+Shift+M to switch to device mode, and set the width to {width}."
        )
    for act in action_trace:
        cleaned = act.strip()
        if cleaned and cleaned not in steps:
            steps.append(cleaned)
    return steps


def _parse_viewport(screen_size: str) -> tuple[int, int]:
    if "x" in screen_size:
        parts = screen_size.split("x", 1)
        try:
            return int(parts[0]), int(parts[1])
        except ValueError:
            pass
    return 1440, 900


def _is_dangerous_button(text: str) -> bool:
    low = text.strip().lower()
    return any(word in low for word in DANGEROUS_ACTION_WORDS)


_DESCRIBE_WHERE_JS = r"""
(sel) => {
  if (!sel) return '';
  let el = null;
  try { el = document.querySelector(sel); } catch (e) {}
  if (!el) return '';
  let target = el;
  let r = target.getBoundingClientRect();
  if (r.width <= 1 || r.height <= 1) {
    if (el.parentElement) {
      target = el.parentElement;
      r = target.getBoundingClientRect();
    }
  }
  const vw = document.documentElement.clientWidth || window.innerWidth || 1200;
  const docH = Math.max(document.body ? document.body.scrollHeight : 1, 1);
  const absY = r.top + window.scrollY;
  const cx = r.left + r.width / 2;

  const horiz = cx < vw * 0.33 ? 'left side' : (cx > vw * 0.66 ? 'right side' : 'center');
  const vert = absY < 180 ? 'top' : (absY > docH * 0.72 ? 'bottom' : 'middle');

  if (target.closest('header, nav')) {
    return `${vert} ${horiz} of the header`;
  }
  if (target.closest('footer')) {
    return 'footer at the bottom of the page';
  }
  if (target.closest('form')) {
    return `form in the ${vert} of the page`;
  }
  const sec = target.closest('section, article, main');
  if (sec) {
    const h = sec.querySelector('h1, h2, h3');
    const htxt = h ? (h.innerText || '').trim().replace(/\s+/g, ' ').slice(0, 45) : '';
    if (htxt) {
      return `${vert} of the page in the "${htxt}" section`;
    }
  }
  return `${vert} ${horiz} of the page`;
}
"""


async def _describe_where(page: Page, selector: str, fallback: str) -> str:
    try:
        loc = await page.evaluate(_DESCRIBE_WHERE_JS, selector)
        if loc:
            return str(loc)
    except Exception:
        pass
    return fallback or "main page area"


async def capture_evidence_screenshot(
    page: Page,
    selectors: list[str],
    out_path: Path,
    run_dir: Path,
    viewport: tuple[int, int] | None = None,
    label: str = "Issue",
) -> tuple[str, bool]:
    """
    Draw a red box and short label on the target area, capture screenshot, and restore page.

    Returns (relative_path, visual_target_confirmed).
    """
    if viewport:
        await page.set_viewport_size({"width": viewport[0], "height": viewport[1]})
        await asyncio.sleep(0.2)

    valid_selectors = [s for s in selectors if s]
    target_confirmed = not bool(valid_selectors)
    try:
        if valid_selectors:
            target_confirmed = await page.evaluate(
                """({sels, labelText}) => {
                  window.__ssHighlights = [];
                  window.__ssBadges = [];
                  let anyVisible = false;
                  for (const sel of sels) {
                    try {
                      let el = document.querySelector(sel);
                      if (!el) continue;
                      let rect = el.getBoundingClientRect();
                      // For broken/0-height elements, highlight parent container
                      if ((rect.width <= 1 || rect.height <= 1) && el.parentElement) {
                        el = el.parentElement;
                        rect = el.getBoundingClientRect();
                      }
                      if (rect.width > 1 && rect.height > 1) {
                        anyVisible = true;
                      }
                      window.__ssHighlights.push({
                        el,
                        outline: el.style.outline,
                        outlineOffset: el.style.outlineOffset,
                        boxShadow: el.style.boxShadow,
                      });
                      el.style.outline = '4px solid #ef4444';
                      el.style.outlineOffset = '2px';
                      el.style.boxShadow = '0 0 0 6px rgba(239, 68, 68, 0.22)';
                    } catch (e) {}
                  }
                  const first = window.__ssHighlights[0]?.el;
                  if (first && first.scrollIntoView) {
                    first.scrollIntoView({ behavior: 'instant', block: 'center', inline: 'nearest' });
                  }
                  if (first && labelText) {
                    const fr = first.getBoundingClientRect();
                    const badge = document.createElement('div');
                    badge.textContent = labelText;
                    badge.style.position = 'fixed';
                    badge.style.left = Math.max(8, Math.min(window.innerWidth - 180, fr.left)) + 'px';
                    badge.style.top = Math.max(8, fr.top > 36 ? fr.top - 30 : fr.bottom + 6) + 'px';
                    badge.style.background = '#ef4444';
                    badge.style.color = '#ffffff';
                    badge.style.fontFamily = 'Inter, system-ui, sans-serif';
                    badge.style.fontSize = '12px';
                    badge.style.fontWeight = '700';
                    badge.style.padding = '4px 10px';
                    badge.style.borderRadius = '6px';
                    badge.style.zIndex = '2147483647';
                    badge.style.boxShadow = '0 2px 6px rgba(0,0,0,0.3)';
                    badge.style.pointerEvents = 'none';
                    document.body.appendChild(badge);
                    window.__ssBadges.push(badge);
                  }
                  return anyVisible;
                }""",
                {"sels": valid_selectors, "labelText": label},
            )
            await asyncio.sleep(0.15)

        await page.screenshot(path=str(out_path), full_page=not bool(valid_selectors))
    finally:
        try:
            await page.evaluate(
                """() => {
                  for (const item of (window.__ssHighlights || [])) {
                    item.el.style.outline = item.outline || '';
                    item.el.style.outlineOffset = item.outlineOffset || '';
                    item.el.style.boxShadow = item.boxShadow || '';
                  }
                  for (const b of (window.__ssBadges || [])) {
                    b.remove();
                  }
                  window.__ssHighlights = [];
                  window.__ssBadges = [];
                }"""
            )
        except Exception:
            pass

    ok = out_path.exists() and out_path.stat().st_size > 1500
    return out_path.relative_to(run_dir).as_posix(), bool(ok and target_confirmed)


async def _check_link_http(
    client: httpx.AsyncClient,
    url: str,
    cache: dict[str, tuple[int | None, str, bool]],
) -> tuple[int | None, str, bool]:
    """
    Check HTTP status using HEAD with GET fallback.

    Returns (status_code, error_text, is_timeout).
    """
    if url in cache:
        return cache[url]
    try:
        resp = await client.head(url)
        if resp.status_code in {400, 405, 501}:
            async with client.stream("GET", url) as get_resp:
                result = (get_resp.status_code, "", False)
        else:
            result = (resp.status_code, "", False)
    except httpx.TimeoutException as exc:
        result = (None, str(exc)[:180], True)
    except Exception:
        try:
            async with client.stream("GET", url) as get_resp:
                result = (get_resp.status_code, "", False)
        except httpx.TimeoutException as exc:
            result = (None, str(exc)[:180], True)
        except Exception as exc:
            is_to = "timed out" in str(exc).lower() or "timeout" in str(exc).lower()
            result = (None, str(exc)[:180], is_to)
    cache[url] = result
    return result


_LAYOUT_CHECK_JS = r"""
() => {
  const vw = document.documentElement.clientWidth || window.innerWidth;
  const scrollW = document.documentElement.scrollWidth;

  function cssPath(el) {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return '#' + CSS.escape(el.id);
    const parts = [];
    let curr = el;
    while (curr && curr.nodeType === 1 && curr !== document.body && curr !== document.documentElement) {
      let sel = curr.tagName.toLowerCase();
      if (curr.id) {
        parts.unshift('#' + CSS.escape(curr.id));
        break;
      }
      const parent = curr.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(c => c.tagName === curr.tagName);
        if (siblings.length > 1) sel += `:nth-of-type(${siblings.indexOf(curr) + 1})`;
      }
      parts.unshift(sel);
      curr = parent;
    }
    return parts.join(' > ') || el.tagName.toLowerCase();
  }

  function isVisible(el) {
    if (!el) return false;
    let curr = el;
    while (curr && curr.nodeType === 1) {
      const style = window.getComputedStyle(curr);
      if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity || '1') <= 0.05) {
        return false;
      }
      if (curr.hasAttribute('hidden') || curr.getAttribute('aria-hidden') === 'true' || curr.hasAttribute('inert')) {
        return false;
      }
      curr = curr.parentElement;
    }
    const r = el.getBoundingClientRect();
    return r.width > 1 && r.height > 1;
  }

  function isIgnoredContainer(el) {
    return Boolean(el.closest(
      '[class*="carousel" i], [class*="slider" i], [class*="swiper" i], [class*="slick" i], ' +
      '[class*="marquee" i], [aria-roledescription="carousel"], [class*="drawer" i], ' +
      '[class*="off-canvas" i], [id*="cookie" i], [class*="cookie" i], [class*="consent" i], ' +
      '[id*="onetrust" i], [class*="cky-" i], [id*="hubspot" i], [id*="intercom" i], ' +
      '[class*="intercom" i], [class*="drift" i], [class*="crisp" i], [class*="tawk" i], ' +
      '[class*="grecaptcha" i]'
    ));
  }

  // 1. Horizontal overflow & off-screen elements (excluding carousels/drawers)
  const horizontalOverflow = scrollW > vw + 3;
  const offscreen = [];
  if (horizontalOverflow) {
    const allVis = Array.from(document.querySelectorAll('body *')).filter(el => {
      if (!isVisible(el) || isIgnoredContainer(el)) return false;
      const tag = el.tagName.toLowerCase();
      if (['script', 'style', 'noscript', 'svg', 'path', 'br', 'hr', 'main', 'section'].includes(tag)) return false;
      return true;
    });

    for (const el of allVis) {
      let curr = el;
      let insideScroll = false;
      while (curr && curr !== document.body) {
        const st = window.getComputedStyle(curr);
        if (st.overflowX === 'auto' || st.overflowX === 'scroll' || st.overflowX === 'hidden') {
          insideScroll = true;
          break;
        }
        curr = curr.parentElement;
      }
      if (insideScroll) continue;
      const r = el.getBoundingClientRect();
      if (r.right > vw + 6) {
        offscreen.push({
          selector: cssPath(el),
          right: Math.round(r.right),
          vw,
          childCount: el.querySelectorAll('*').length,
          text: (el.innerText || '').trim().slice(0, 60),
        });
      }
    }
    offscreen.sort((a, b) => (b.right - a.right) || (a.childCount - b.childCount));
  }

  // 2. Overlapping elements (ignore parent/child, header/nav, fixed layers, carousels, widgets)
  const candidates = Array.from(document.querySelectorAll(
    'h1, h2, h3, h4, p, a, button, img, input, textarea, select, [class*="badge"], [class*="ribbon"], [class*="card"], [class*="alert"]'
  )).filter(el => {
    if (!isVisible(el) || isIgnoredContainer(el)) return false;
    if (el.closest('header, nav')) return false;
    const s = window.getComputedStyle(el);
    if (s.position === 'fixed' || s.position === 'sticky') return false;
    return true;
  }).slice(0, 120);

  const overlaps = [];
  for (let i = 0; i < candidates.length; i++) {
    const a = candidates[i];
    const ra = a.getBoundingClientRect();
    for (let j = i + 1; j < candidates.length; j++) {
      const b = candidates[j];
      if (a.contains(b) || b.contains(a)) continue;
      const rb = b.getBoundingClientRect();
      const ox = Math.min(ra.right, rb.right) - Math.max(ra.left, rb.left);
      const oy = Math.min(ra.bottom, rb.bottom) - Math.max(ra.top, rb.top);
      if (ox >= 14 && oy >= 14) {
        // Confirm neither has negative z-index decorative intent without text/control
        const aHasText = (a.innerText || a.alt || '').trim().length > 0 || ['input', 'button', 'a'].includes(a.tagName.toLowerCase());
        const bHasText = (b.innerText || b.alt || '').trim().length > 0 || ['input', 'button', 'a'].includes(b.tagName.toLowerCase());
        if (!aHasText && !bHasText) continue;
        overlaps.push({
          selectorA: cssPath(a),
          selectorB: cssPath(b),
          overlapPx: `${Math.round(ox)}x${Math.round(oy)}px`,
          desc: `${(a.innerText || a.tagName).trim().slice(0, 28)} overlaps ${(b.innerText || b.tagName).trim().slice(0, 28)}`,
        });
        if (overlaps.length >= 6) break;
      }
    }
    if (overlaps.length >= 6) break;
  }

  // 3. Clipped text (ignore sr-only, ellipsis intentional cards with single line if minor, multi-child wrappers)
  const clipped = [];
  for (const el of Array.from(document.querySelectorAll('h1, h2, h3, p, a, button, span, div')).slice(0, 200)) {
    if (!isVisible(el) || isIgnoredContainer(el)) continue;
    const s = window.getComputedStyle(el);
    if (s.textOverflow === 'ellipsis' && s.whiteSpace === 'nowrap') continue;
    const clipsX = (s.overflowX === 'hidden' || s.overflowX === 'clip') && el.scrollWidth > el.clientWidth + 8;
    const clipsY = (s.overflowY === 'hidden' || s.overflowY === 'clip') && el.scrollHeight > el.clientHeight + 10;
    if ((clipsX || clipsY) && el.clientWidth > 20 && el.clientHeight > 14 && (el.innerText || '').trim().length > 0) {
      if (el.children.length > 2) continue;
      clipped.push({
        selector: cssPath(el),
        text: (el.innerText || '').trim().slice(0, 60),
        scrollWidth: el.scrollWidth,
        clientWidth: el.clientWidth,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
      });
      if (clipped.length >= 5) break;
    }
  }

  // 4. Small tap targets on mobile/tablet
  const smallTargets = [];
  if (vw <= 800) {
    const tapEls = Array.from(document.querySelectorAll('button, input:not([type="hidden"]), select, textarea, nav a, .btn'));
    for (const el of tapEls) {
      if (!isVisible(el) || isIgnoredContainer(el)) continue;
      const r = el.getBoundingClientRect();
      if (r.width < 32 || r.height < 32) {
        smallTargets.push({
          selector: cssPath(el),
          size: `${Math.round(r.width)}x${Math.round(r.height)}px`,
          text: (el.innerText || el.getAttribute('aria-label') || el.name || '').trim().slice(0, 50),
        });
        if (smallTargets.length >= 6) break;
      }
    }
  }

  // 5. Key visibility + mobile menu detection
  const h1Els = Array.from(document.querySelectorAll('h1'));
  const h1Visible = h1Els.some(isVisible);

  const navLinks = Array.from(document.querySelectorAll('header nav a, nav a')).filter(a => {
    const txt = (a.innerText || a.getAttribute('aria-label') || '').trim();
    return txt.length > 0 && isVisible(a);
  });
  const navPresent = document.querySelectorAll('header nav a, nav a').length > 0;
  const navVisible = navLinks.length > 0;

  // Find potential menu toggle button in header / top bar
  let menuToggleSelector = '';
  let menuToggleLabel = '';
  const toggleCandidates = Array.from(document.querySelectorAll(
    'header button, header [role="button"], nav button, ' +
    'button[aria-controls], button[aria-expanded], ' +
    'button[aria-label*="menu" i], button[aria-label*="nav" i], ' +
    '[class*="hamburger" i], [class*="menu-toggle" i], [class*="nav-toggle" i], [class*="navbar-toggler" i]'
  )).filter(b => !isIgnoredContainer(b) && isVisible(b));

  for (const b of toggleCandidates) {
    const r = b.getBoundingClientRect();
    if (r.top > 180) continue;
    const hint = (
      (b.getAttribute('aria-label') || '') + ' ' +
      (b.className || '') + ' ' +
      (b.innerText || '') + ' ' +
      (b.getAttribute('aria-controls') || '')
    ).toLowerCase();
    const looksLikeMenu = /menu|nav|toggle|hamburger|burger|bars|drawer/.test(hint) || b.hasAttribute('aria-expanded') || b.hasAttribute('aria-controls') || Boolean(b.querySelector('svg'));
    if (looksLikeMenu) {
      menuToggleSelector = cssPath(b);
      menuToggleLabel = (b.getAttribute('aria-label') || b.innerText || 'Menu').trim().slice(0, 40) || 'Menu';
      break;
    }
  }

  const ctaEls = Array.from(document.querySelectorAll('main a.btn-primary, main button.btn-primary, main a.btn, main button, a[href*="contact"], button[type="submit"]'));
  const ctaPresent = ctaEls.length > 0;
  const ctaVisible = ctaEls.some(isVisible);
  const formEls = Array.from(document.querySelectorAll('form')).filter(f => !isIgnoredContainer(f));
  const formPresent = formEls.length > 0;
  const formVisible = formEls.some(isVisible);

  return {
    vw,
    scrollW,
    horizontalOverflow,
    offscreen: offscreen.slice(0, 5),
    overlaps,
    clipped,
    smallTargets,
    visibility: {
      h1Count: h1Els.length,
      h1Visible,
      navPresent,
      navVisible,
      menuToggleSelector,
      menuToggleLabel,
      ctaPresent,
      ctaVisible,
      formPresent,
      formVisible,
    },
  };
}
"""


async def _test_mobile_menu_interaction(page: Page, toggle_selector: str) -> tuple[bool, int]:
    """Tap a mobile menu button and verify whether usable navigation links appear."""
    try:
        loc = page.locator(toggle_selector).first
        if await loc.count() == 0 or not await loc.is_visible():
            return False, 0
        await loc.click()
        await asyncio.sleep(0.45)
        visible_count = await page.evaluate(
            """() => {
              const vw = document.documentElement.clientWidth || window.innerWidth;
              const links = Array.from(document.querySelectorAll(
                'header a, nav a, [role="menu"] a, [role="navigation"] a, [class*="menu" i] a, [class*="drawer" i] a'
              ));
              let count = 0;
              for (const a of links) {
                const st = window.getComputedStyle(a);
                if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity || '1') <= 0.05) continue;
                const r = a.getBoundingClientRect();
                if (r.width > 10 && r.height > 10 && r.right > 0 && r.left < vw && (a.innerText || '').trim().length > 0) {
                  count++;
                }
              }
              return count;
            }"""
        )
        return visible_count >= 2, int(visible_count)
    except Exception:
        return False, 0


async def _run_button_checks(
    context: BrowserContext,
    inv: PageInventory,
    checks: list[CheckResult],
) -> None:
    """Click safe visible buttons from fresh page states and detect unresponsive buttons."""
    slug = page_slug(inv.url)
    for idx, btn in enumerate(inv.buttons):
        if btn.is_submit or not btn.is_visible or btn.in_carousel_or_drawer:
            continue
        label = btn.text or "button"
        cid = f"btn_{slug}_{idx}"
        if btn.disabled:
            checks.append(
                CheckResult(
                    check_id=cid,
                    check_type="button",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=btn.selector,
                    region="Buttons",
                    title=f"Disabled button '{label}' skipped",
                    observed_value="disabled=true",
                    expected_value="Enabled button",
                )
            )
            continue

        if _is_dangerous_button(label):
            checks.append(
                CheckResult(
                    check_id=cid,
                    check_type="button",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=btn.selector,
                    region="Buttons",
                    title=f"Skipped sensitive button '{label}'",
                    observed_value="Matched safety exclusion list",
                )
            )
            continue

        page = await context.new_page()
        page.set_default_timeout(ACTION_TIMEOUT_MS)
        requests_fired: list[str] = []
        dialogs_seen: list[str] = []
        try:
            await page.goto(inv.url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            try:
                await page.wait_for_load_state("networkidle", timeout=3_000)
            except Exception:
                pass
            await dismiss_overlays_and_settle(page)

            loc = page.locator(btn.selector).first
            if await loc.count() == 0 or not await loc.is_visible():
                checks.append(
                    CheckResult(
                        check_id=cid,
                        check_type="button",
                        status="skipped",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=btn.selector,
                        region="Buttons",
                        title=f"Button '{label}' not visible after page settle",
                        observed_value="Not visible",
                    )
                )
                continue

            before_url = page.url
            before_snap = await page.evaluate(
                """(sel) => {
                  const el = document.querySelector(sel);
                  const attrs = el ? Array.from(el.attributes).map(a => a.name + '=' + a.value).join(';') : '';
                  return {
                    htmlLen: document.body.innerHTML.length,
                    text: document.body.innerText,
                    attrs,
                    scrollY: window.scrollY,
                  };
                }""",
                btn.selector,
            )

            page.on("request", lambda req: requests_fired.append(req.url))

            async def handle_dialog(d):
                dialogs_seen.append(d.message)
                await d.dismiss()

            page.on("dialog", lambda d: asyncio.create_task(handle_dialog(d)))

            await loc.click()
            await asyncio.sleep(0.45)

            after_url = page.url
            after_snap = await page.evaluate(
                """(sel) => {
                  const el = document.querySelector(sel);
                  const attrs = el ? Array.from(el.attributes).map(a => a.name + '=' + a.value).join(';') : '';
                  return {
                    htmlLen: document.body.innerHTML.length,
                    text: document.body.innerText,
                    attrs,
                    scrollY: window.scrollY,
                  };
                }""",
                btn.selector,
            )

            reacted = (
                after_url != before_url
                or len(requests_fired) > 0
                or len(dialogs_seen) > 0
                or after_snap["htmlLen"] != before_snap["htmlLen"]
                or after_snap["text"] != before_snap["text"]
                or after_snap["attrs"] != before_snap["attrs"]
                or abs(after_snap["scrollY"] - before_snap["scrollY"]) > 5
            )

            if reacted:
                checks.append(
                    CheckResult(
                        check_id=cid,
                        check_type="button",
                        status="pass",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=btn.selector,
                        region="Buttons",
                        title=f"Button '{label}' works when clicked",
                        observed_value="Page responded to click",
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        check_id=cid,
                        check_type="button",
                        status="fail",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=btn.selector,
                        selectors=[btn.selector],
                        region="Buttons",
                        title=f'Button "{label}" does nothing when clicked',
                        observed_value="Clicked button produced no page change, request, or popup",
                        expected_value="Page opens a file, navigates, or shows feedback",
                        rule_severity="High",
                        rule_category="Functional",
                        bucket="main",
                        what_is_wrong=f'Clicking the "{label}" button produces no response on the page.',
                        why_it_matters="Visitors who click this button get stuck with nothing happening.",
                        what_should_happen=f'Clicking "{label}" should open the requested content or show a visible response.',
                        what_actually_happens=f'Nothing changes on the page after clicking "{label}".',
                        how_to_fix=f'Connect the "{label}" button to its destination link or click action.',
                        evidence_label="Dead button",
                        action_trace=[f'Click the "{label}" button.'],
                        dedupe_key=f"dead_button:{label.lower()}:{btn.selector}",
                    )
                )
        except Exception as exc:
            checks.append(
                CheckResult(
                    check_id=cid,
                    check_type="button",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=btn.selector,
                    region="Buttons",
                    title=f"Button '{label}' check skipped",
                    observed_value=str(exc)[:180],
                )
            )
        finally:
            await page.close()


async def _run_form_checks(
    context: BrowserContext,
    inv: PageInventory,
    allow_form_submission: bool,
    checks: list[CheckResult],
) -> None:
    """Test required validation, invalid email rejection, and dummy-data form submission."""
    slug = page_slug(inv.url)
    for idx, form in enumerate(inv.forms):
        prefix = f"form_{slug}_{idx}"
        has_required = any(f.required for f in form.fields)
        email_fields = [
            f for f in form.fields if f.field_type == "email" or "email" in (f.name + f.label).lower()
        ]

        # 1. Required-field validation
        if has_required and form.submit_selector:
            page = await context.new_page()
            page.set_default_timeout(ACTION_TIMEOUT_MS)
            try:
                await page.goto(inv.url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                await dismiss_overlays_and_settle(page)
                submit_loc = page.locator(form.submit_selector).first
                if await submit_loc.count() > 0 and await submit_loc.is_visible():
                    before_url = page.url
                    reqs: list[str] = []
                    page.on("request", lambda r: reqs.append(r.url))
                    await submit_loc.click()
                    await asyncio.sleep(0.35)
                    invalid_count = await page.evaluate(
                        "(sel) => { const f = document.querySelector(sel); return f ? f.querySelectorAll(':invalid').length : 0; }",
                        form.selector,
                    )
                    blocked = invalid_count > 0 or (page.url == before_url and len(reqs) == 0)
                    checks.append(
                        CheckResult(
                            check_id=f"{prefix}_req",
                            check_type="form",
                            status="pass" if blocked else "fail",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=form.selector,
                            selectors=[form.selector],
                            region="Form validation",
                            title="Required-field validation blocks empty form" if blocked else "Form submits even when required fields are empty",
                            observed_value=f"invalid_fields={invalid_count}, requests={len(reqs)}",
                            expected_value="Empty required submission blocked with a prompt",
                            rule_severity="Medium",
                            rule_category="Functional",
                            bucket="main",
                            what_is_wrong="The form can be submitted even when required fields are left blank.",
                            why_it_matters="Visitors can accidentally send incomplete information without warning.",
                            what_should_happen="The form should highlight missing required fields and stop submission.",
                            what_actually_happens="The form does not stop empty submission.",
                            how_to_fix="Mark required fields properly and show a clear message before sending.",
                            evidence_label="Validation missing",
                            action_trace=["Leave all required form fields empty and click the submit button."],
                            dedupe_key=f"form_req:{form.selector}",
                        )
                    )
            finally:
                await page.close()
        else:
            checks.append(
                CheckResult(
                    check_id=f"{prefix}_req",
                    check_type="form",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=form.selector,
                    region="Form validation",
                    title="Required-field validation skipped (no required fields found)",
                    observed_value="No required fields declared",
                )
            )

        # 2. Invalid email validation
        if email_fields and form.submit_selector:
            page = await context.new_page()
            page.set_default_timeout(ACTION_TIMEOUT_MS)
            try:
                await page.goto(inv.url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
                await dismiss_overlays_and_settle(page)
                for fld in form.fields:
                    if fld.field_type in {"hidden", "submit", "button", "reset"}:
                        continue
                    loc = page.locator(fld.selector).first
                    if await loc.count() == 0 or not await loc.is_visible():
                        continue
                    if fld in email_fields:
                        await loc.fill("not-an-email")
                    elif fld.tag == "textarea" or fld.field_type in {"text", "search", "tel", "url"}:
                        await loc.fill("QA Validation Test")
                reqs_invalid: list[str] = []
                page.on("request", lambda r: reqs_invalid.append(r.url))
                await page.locator(form.submit_selector).first.click()
                await asyncio.sleep(0.35)
                invalid_email = await page.evaluate(
                    """(sel) => {
                      const f = document.querySelector(sel);
                      return f ? f.querySelectorAll('input[type="email"]:invalid, :invalid').length : 0;
                    }""",
                    form.selector,
                )
                caught = invalid_email > 0 or len(reqs_invalid) == 0
                checks.append(
                    CheckResult(
                        check_id=f"{prefix}_email",
                        check_type="form",
                        status="pass" if caught else "fail",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=email_fields[0].selector,
                        selectors=[email_fields[0].selector],
                        region="Form validation",
                        title="Invalid email format is rejected" if caught else "Form accepts an invalid email address",
                        observed_value=f"invalid_count={invalid_email}, requests={len(reqs_invalid)}",
                        expected_value="Invalid email rejected before submit",
                        rule_severity="Medium",
                        rule_category="Functional",
                        bucket="main",
                        what_is_wrong="The email field accepts invalid addresses like 'not-an-email'.",
                        why_it_matters="Typos in email addresses prevent the team from replying to visitors.",
                        what_should_happen="The form should ask the visitor to enter a valid email address.",
                        what_actually_happens="The invalid email is accepted without an error prompt.",
                        how_to_fix="Set the email input type to email and validate format before sending.",
                        evidence_label="Invalid email accepted",
                        action_trace=["Type 'not-an-email' into the email box and click the submit button."],
                        dedupe_key=f"form_email:{form.selector}",
                    )
                )
            finally:
                await page.close()

        # 3. Valid dummy data submission
        cid_sub = f"{prefix}_submit"
        if not allow_form_submission:
            checks.append(
                CheckResult(
                    check_id=cid_sub,
                    check_type="form",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=form.selector,
                    region="Form submission",
                    title="Form submission skipped (read-only safety mode)",
                    observed_value="allow_form_submission=false",
                )
            )
            continue

        if not form.submit_selector:
            checks.append(
                CheckResult(
                    check_id=cid_sub,
                    check_type="form",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=form.selector,
                    region="Form submission",
                    title="Form submission skipped (no submit button found)",
                    observed_value="Missing submit button",
                )
            )
            continue

        page = await context.new_page()
        page.set_default_timeout(ACTION_TIMEOUT_MS)
        form_responses: list[tuple[str, int]] = []
        try:
            await page.goto(inv.url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            await dismiss_overlays_and_settle(page)
            for fld in form.fields:
                if fld.field_type in {"hidden", "submit", "button", "reset", "file"}:
                    continue
                loc = page.locator(fld.selector).first
                if await loc.count() == 0 or not await loc.is_visible():
                    continue
                if fld.field_type == "email" or "email" in (fld.name + fld.label).lower():
                    await loc.fill("qa.tester@example.com")
                elif fld.field_type == "checkbox":
                    await loc.check()
                elif fld.tag == "select":
                    opts = await loc.locator("option").all_inner_texts()
                    if len(opts) > 1:
                        await loc.select_option(index=1)
                elif fld.tag == "textarea":
                    await loc.fill("Automated QA verification test inquiry from SiteSentinel.")
                elif fld.field_type == "tel":
                    await loc.fill("5550101234")
                elif fld.field_type == "password":
                    await loc.fill("TestPass!234")
                else:
                    await loc.fill("Alex Tester")

            def on_form_resp(resp):
                if resp.request.method in {"POST", "PUT", "PATCH"} or resp.request.resource_type in {"fetch", "xhr", "document"}:
                    form_responses.append((resp.url, resp.status))

            page.on("response", on_form_resp)
            before_url = page.url
            before_text = await page.evaluate("() => document.body.innerText")
            await page.locator(form.submit_selector).first.click()
            await asyncio.sleep(0.9)

            after_url = page.url
            after_text = await page.evaluate("() => document.body.innerText")
            error_statuses = [(u, s) for u, s in form_responses if s >= 400]
            has_error_ui = await page.evaluate(
                """() => {
                  const err = document.querySelector('.alert-error, [role="alert"].error, .error-message');
                  return err && err.offsetParent !== null ? err.innerText.trim() : '';
                }"""
            )

            if error_statuses or has_error_ui:
                status_str = ", ".join(f"HTTP {s} ({u})" for u, s in error_statuses) or has_error_ui
                http_code = error_statuses[0][1] if error_statuses else None
                sev = "Critical" if (http_code and http_code >= 500) else "High"
                checks.append(
                    CheckResult(
                        check_id=cid_sub,
                        check_type="form",
                        status="fail",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=form.selector,
                        selectors=[form.selector],
                        region="Form submission",
                        title="Contact form fails with a server error when submitted",
                        observed_value=f"{status_str}; UI feedback: {has_error_ui[:160]}".strip("; "),
                        expected_value="Confirmation message after valid submit",
                        http_status=http_code,
                        rule_severity=sev,
                        rule_category="Functional",
                        bucket="main",
                        what_is_wrong="Submitting valid information in the form fails and displays a server error message.",
                        why_it_matters="Visitors cannot contact you or submit requests, causing lost leads.",
                        what_should_happen="The form should send the message and display a clear thank-you confirmation.",
                        what_actually_happens=f"An error notice appears instead of confirmation ({has_error_ui or status_str}).",
                        how_to_fix="Fix the server mail/form handler so valid form submissions succeed cleanly.",
                        evidence_label="Form submit failed",
                        action_trace=[
                            "Fill in every required field in the form with valid test details.",
                            "Click the submit button and wait for the page response.",
                        ],
                        dedupe_key=f"form_submit_err:{form.selector}:{status_str}",
                    )
                )
            elif after_url != before_url or after_text != before_text or form_responses:
                checks.append(
                    CheckResult(
                        check_id=cid_sub,
                        check_type="form",
                        status="pass",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=form.selector,
                        region="Form submission",
                        title="Form submits valid data cleanly",
                        observed_value="Form submitted without error",
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        check_id=cid_sub,
                        check_type="form",
                        status="fail",
                        page_url=inv.url,
                        screen_size="1440x900",
                        selector=form.selector,
                        selectors=[form.selector],
                        region="Form submission",
                        title="Form shows no response after submitting valid details",
                        observed_value="No URL change, confirmation text, or network request",
                        expected_value="Visible confirmation message or redirect",
                        rule_severity="High",
                        rule_category="Functional",
                        bucket="main",
                        what_is_wrong="Submitting valid details in the form shows no confirmation or error message.",
                        why_it_matters="Visitors cannot tell whether their message was sent.",
                        what_should_happen="The form should display a clear confirmation message after submission.",
                        what_actually_happens="Nothing happens when clicking submit.",
                        how_to_fix="Ensure the submit action sends the data and shows a confirmation notice.",
                        evidence_label="No form feedback",
                        action_trace=[
                            "Fill in valid details in the form.",
                            "Click the submit button and look for confirmation.",
                        ],
                        dedupe_key=f"form_no_feedback:{form.selector}",
                    )
                )
        except Exception as exc:
            checks.append(
                CheckResult(
                    check_id=cid_sub,
                    check_type="form",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    selector=form.selector,
                    region="Form submission",
                    title="Form submission check skipped",
                    observed_value=str(exc)[:180],
                )
            )
        finally:
            await page.close()


async def _verify_candidate_in_fresh_context(
    browser: Browser,
    cand: CheckResult,
    http_client: httpx.AsyncClient,
    allow_form_submission: bool,
    run_dir: Path,
    evidence_dir: Path,
) -> CheckResult:
    """
    Reproduce a candidate failure in a brand-new isolated browser context.

    Captures red-box + labeled evidence (plus before/after for clicks & forms) and computes
    exact plain-language location & action trace. Rejects non-reproducible candidates.
    """
    vp_w, vp_h = _parse_viewport(cand.screen_size)
    context = await browser.new_context(viewport={"width": vp_w, "height": vp_h})
    page = await context.new_page()
    page.set_default_timeout(ACTION_TIMEOUT_MS)

    ev_path = evidence_dir / f"{cand.check_id}.png"
    before_path = evidence_dir / f"{cand.check_id}_before.png"
    after_path = evidence_dir / f"{cand.check_id}_after.png"
    sels = cand.selectors or ([cand.selector] if cand.selector else [])

    try:
        # Link HTTP verification (fresh request)
        if cand.check_type == "link":
            href_url = cand.expected_value if cand.expected_value.startswith("http") else ""
            if "->" in cand.observed_value and cand.observed_value.startswith("http"):
                target_url = cand.observed_value.split("->", 1)[0].strip()
                fresh_cache: dict[str, tuple[int | None, str, bool]] = {}
                st, err, is_to = await _check_link_http(http_client, target_url, fresh_cache)
                if is_to or st in {401, 403, 429} or (st is not None and st < 400):
                    return cand.model_copy(
                        update={
                            "status": "skipped",
                            "verified": False,
                            "verify_note": f"Rejected on re-check (status={st}, timeout={is_to})",
                        }
                    )
                cand.http_status = st

            await page.goto(cand.page_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            await dismiss_overlays_and_settle(page)
            where_txt = await _describe_where(page, cand.selector, "navigation or page links")
            rel_ev, ok = await capture_evidence_screenshot(
                page, sels, ev_path, run_dir, viewport=(vp_w, vp_h), label=cand.evidence_label or "Broken link"
            )
            if not ok:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Link not visibly located in fresh context"})
            return cand.model_copy(
                update={
                    "verified": True,
                    "where_on_page": where_txt,
                    "evidence_screenshot": rel_ev,
                }
            )

        # Page load 404/5xx verification
        if cand.check_type == "navigation":
            resp = await page.goto(cand.page_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            st = resp.status if resp else None
            if st is not None and st < 400:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": f"Page loaded HTTP {st} on retry"})
            await asyncio.sleep(0.25)
            rel_ev, _ = await capture_evidence_screenshot(
                page, [], ev_path, run_dir, viewport=(vp_w, vp_h), label=f"Page error ({st or 'unreachable'})"
            )
            return cand.model_copy(
                update={
                    "verified": True,
                    "http_status": st,
                    "where_on_page": "entire page",
                    "evidence_screenshot": rel_ev,
                }
            )

        # Load page cleanly in fresh context for interactive/visual/media checks
        console_errs: list[str] = []
        net_errs: list[str] = []
        page.on("console", lambda m: console_errs.append(m.text) if m.type == "error" else None)
        page.on("pageerror", lambda e: console_errs.append(str(e)))
        page.on("response", lambda r: net_errs.append(f"{r.url} ({r.status})") if r.status >= 400 else None)

        resp = await page.goto(cand.page_url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        try:
            await page.wait_for_load_state("networkidle", timeout=3_000)
        except Exception:
            pass
        await dismiss_overlays_and_settle(page)

        if cand.check_type == "console":
            if not console_errs:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Console error did not reproduce"})
            rel_ev, _ = await capture_evidence_screenshot(page, [], ev_path, run_dir, viewport=(vp_w, vp_h), label="Script error")
            return cand.model_copy(
                update={
                    "verified": True,
                    "console_error": "; ".join(console_errs[:3])[:300],
                    "where_on_page": "background page scripts",
                    "evidence_screenshot": rel_ev,
                }
            )

        if cand.check_type == "network":
            if not net_errs:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Network error did not reproduce"})
            rel_ev, _ = await capture_evidence_screenshot(page, [], ev_path, run_dir, viewport=(vp_w, vp_h), label="Failed resource")
            return cand.model_copy(
                update={
                    "verified": True,
                    "where_on_page": "page assets and requests",
                    "evidence_screenshot": rel_ev,
                }
            )

        if cand.check_type == "image":
            img_info = await page.evaluate(
                """(sel) => {
                  const im = document.querySelector(sel);
                  if (!im) return null;
                  return { complete: !!im.complete, nw: im.naturalWidth || 0, hasAlt: im.hasAttribute('alt') };
                }""",
                cand.selector,
            )
            if not img_info:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Image missing on retry"})
            is_alt_check = cand.check_id.startswith("img_alt_")
            reproduced = (not img_info["hasAlt"]) if is_alt_check else (not img_info["complete"] or img_info["nw"] == 0)
            if not reproduced:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Image loaded cleanly on retry"})
            where_txt = await _describe_where(page, cand.selector, "image area on the page")
            rel_ev, ok = await capture_evidence_screenshot(
                page, sels, ev_path, run_dir, viewport=(vp_w, vp_h), label=cand.evidence_label or "Broken image"
            )
            if not ok:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Image area not visible"})
            return cand.model_copy(update={"verified": True, "where_on_page": where_txt, "evidence_screenshot": rel_ev})

        if cand.check_type == "button":
            loc = page.locator(cand.selector).first
            if await loc.count() == 0 or not await loc.is_visible():
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Button not visible on retry"})
            where_txt = await _describe_where(page, cand.selector, "button area on the page")
            rel_before, ok_b = await capture_evidence_screenshot(
                page, sels, before_path, run_dir, viewport=(vp_w, vp_h), label="Before click"
            )
            reqs: list[str] = []
            dialogs: list[str] = []
            page.on("request", lambda r: reqs.append(r.url))
            page.on("dialog", lambda d: asyncio.create_task(d.dismiss()) and dialogs.append(d.message))
            before_url = page.url
            before_html = await page.evaluate("() => document.body.innerHTML.length")
            before_txt = await page.evaluate("() => document.body.innerText")
            await loc.click()
            await asyncio.sleep(0.45)
            after_html = await page.evaluate("() => document.body.innerHTML.length")
            after_txt = await page.evaluate("() => document.body.innerText")
            if page.url != before_url or reqs or dialogs or after_html != before_html or after_txt != before_txt:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Button reacted on retry"})
            rel_after, ok_a = await capture_evidence_screenshot(
                page, sels, after_path, run_dir, viewport=(vp_w, vp_h), label="After click (no change)"
            )
            if not (ok_b or ok_a):
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Could not frame button"})
            return cand.model_copy(
                update={
                    "verified": True,
                    "where_on_page": where_txt,
                    "evidence_screenshot": rel_after,
                    "before_screenshot": rel_before,
                    "after_screenshot": rel_after,
                }
            )

        if cand.check_type == "mobile_menu":
            layout = await page.evaluate(_LAYOUT_CHECK_JS)
            vis = layout["visibility"]
            if vis["navVisible"]:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Menu links visible on retry"})
            toggle_sel = vis["menuToggleSelector"]
            if not toggle_sel:
                where_txt = "top of the header"
                rel_ev, _ = await capture_evidence_screenshot(
                    page, ["header"], ev_path, run_dir, viewport=(vp_w, vp_h), label="No menu button"
                )
                return cand.model_copy(update={"verified": True, "where_on_page": where_txt, "evidence_screenshot": rel_ev})

            where_txt = await _describe_where(page, toggle_sel, "top corner of the header")
            rel_before, _ = await capture_evidence_screenshot(
                page, [toggle_sel], before_path, run_dir, viewport=(vp_w, vp_h), label="Before tap"
            )
            opened, count = await _test_mobile_menu_interaction(page, toggle_sel)
            if opened:
                return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": f"Menu opened ({count} links) on retry"})
            rel_after, _ = await capture_evidence_screenshot(
                page, [toggle_sel], after_path, run_dir, viewport=(vp_w, vp_h), label="Menu did not open"
            )
            return cand.model_copy(
                update={
                    "verified": True,
                    "where_on_page": where_txt,
                    "evidence_screenshot": rel_after,
                    "before_screenshot": rel_before,
                    "after_screenshot": rel_after,
                }
            )

        if cand.check_type == "form":
            where_txt = await _describe_where(page, cand.selector, "form on the page")
            rel_before, _ = await capture_evidence_screenshot(
                page, sels, before_path, run_dir, viewport=(vp_w, vp_h), label="Before submit"
            )
            if cand.check_id.endswith("_submit") and allow_form_submission:
                form_resps: list[tuple[str, int]] = []
                page.on("response", lambda r: form_resps.append((r.url, r.status)) if r.request.method in {"POST", "PUT", "PATCH"} or r.request.resource_type in {"fetch", "xhr", "document"} else None)
                inputs = await page.locator(f"{cand.selector} input, {cand.selector} textarea, {cand.selector} select").all()
                for inp in inputs:
                    if not await inp.is_visible():
                        continue
                    tag = (await inp.evaluate("e => e.tagName.toLowerCase()"))
                    ftype = (await inp.get_attribute("type") or tag).lower()
                    name = ((await inp.get_attribute("name")) or "") + ((await inp.get_attribute("id")) or "")
                    if ftype in {"hidden", "submit", "button", "reset", "file"}:
                        continue
                    if ftype == "email" or "email" in name.lower():
                        await inp.fill("qa.tester@example.com")
                    elif tag == "textarea":
                        await inp.fill("Automated QA verification message.")
                    elif ftype == "checkbox":
                        await inp.check()
                    elif tag == "select":
                        await inp.select_option(index=1)
                    else:
                        await inp.fill("Alex Tester")
                sub = page.locator(f'{cand.selector} button[type="submit"], {cand.selector} button:not([type]), {cand.selector} input[type="submit"]').first
                if await sub.count() > 0:
                    await sub.click()
                    await asyncio.sleep(0.9)
                errs = [(u, s) for u, s in form_resps if s >= 400]
                err_ui = await page.evaluate(
                    "() => { const e = document.querySelector('.alert-error, [role=\"alert\"].error, .error-message'); return e && e.offsetParent !== null ? e.innerText.trim() : ''; }"
                )
                if not errs and not err_ui and "no response" not in cand.title.lower():
                    return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Form submitted without error on retry"})
            rel_after, ok_a = await capture_evidence_screenshot(
                page, sels, after_path, run_dir, viewport=(vp_w, vp_h), label=cand.evidence_label or "Form error"
            )
            return cand.model_copy(
                update={
                    "verified": True,
                    "where_on_page": where_txt,
                    "evidence_screenshot": rel_after,
                    "before_screenshot": rel_before,
                    "after_screenshot": rel_after,
                }
            )

        # Layout & visibility checks (overflow, overlap, clipped text, tap targets, visibility)
        layout = await page.evaluate(_LAYOUT_CHECK_JS)
        reproduced = False
        updated_sels = sels
        if cand.check_id.startswith("layout_overflow_"):
            reproduced = bool(layout["horizontalOverflow"])
            if layout["offscreen"]:
                updated_sels = [o["selector"] for o in layout["offscreen"][:2]]
        elif cand.check_id.startswith("layout_overlap_"):
            reproduced = bool(layout["overlaps"])
            if layout["overlaps"]:
                updated_sels = [layout["overlaps"][0]["selectorA"], layout["overlaps"][0]["selectorB"]]
        elif cand.check_id.startswith("layout_clip_"):
            reproduced = bool(layout["clipped"])
        elif cand.check_id.startswith("layout_tap_"):
            reproduced = bool(layout["smallTargets"])
        elif cand.check_id.startswith("vis_h1_"):
            reproduced = not layout["visibility"]["h1Visible"]
        elif cand.check_id.startswith("vis_cta_"):
            reproduced = layout["visibility"]["ctaPresent"] and not layout["visibility"]["ctaVisible"]
        elif cand.check_id.startswith("vis_form_"):
            reproduced = layout["visibility"]["formPresent"] and not layout["visibility"]["formVisible"]
        else:
            reproduced = True

        if not reproduced:
            return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Did not reproduce in fresh context"})

        primary_sel = updated_sels[0] if updated_sels else cand.selector
        where_txt = await _describe_where(page, primary_sel, "main section of the page")
        rel_ev, ok = await capture_evidence_screenshot(
            page, updated_sels, ev_path, run_dir, viewport=(vp_w, vp_h), label=cand.evidence_label or "Visual issue"
        )
        if not ok:
            return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": "Issue target not visibly frameable"})
        return cand.model_copy(
            update={
                "verified": True,
                "selector": primary_sel,
                "selectors": updated_sels,
                "where_on_page": where_txt,
                "evidence_screenshot": rel_ev,
            }
        )
    except Exception as exc:
        return cand.model_copy(update={"status": "skipped", "verified": False, "verify_note": f"Verification error: {str(exc)[:100]}"})
    finally:
        await context.close()


async def _run_page_checks_for_viewports(
    context: BrowserContext,
    inv: PageInventory,
    viewports: list[tuple[str, int, int]],
    http_client: httpx.AsyncClient,
    link_cache: dict[str, tuple[int | None, str, bool]],
    checks: list[CheckResult],
    include_static_asset_checks: bool = True,
) -> None:
    """Run candidate checks (links, images, console/network, layout, mobile menu) on a single page."""
    slug = page_slug(inv.url)
    if inv.load_error or (inv.status_code is not None and inv.status_code >= 400):
        st = inv.status_code
        if st in {401, 403, 429}:
            checks.append(
                CheckResult(
                    check_id=f"nav_{slug}",
                    check_type="navigation",
                    status="skipped",
                    page_url=inv.url,
                    screen_size="1440x900",
                    region="Page load",
                    title=f"Page blocked by bot protection or access control (HTTP {st})",
                    observed_value=f"HTTP {st} (unverified)",
                    expected_value="Accessible without bot block",
                    http_status=st,
                )
            )
            return
        checks.append(
            CheckResult(
                check_id=f"nav_{slug}",
                check_type="navigation",
                status="fail",
                page_url=inv.url,
                screen_size="1440x900",
                region="Page load",
                title=f"Page does not open (error {st or 'connection failed'})",
                observed_value=inv.load_error or f"HTTP {st}",
                expected_value="Page opens normally",
                http_status=st,
                rule_severity="Critical",
                rule_category="Functional",
                bucket="main",
                what_is_wrong=f"Opening this address shows an error page ({st or 'unreachable'}).",
                why_it_matters="Visitors who open or follow a link to this page cannot view any content.",
                what_should_happen="The page should load normally with its expected content.",
                what_actually_happens=f"The server returned error {st}." if st else "The page failed to load.",
                how_to_fix="Restore the missing page or redirect its web address to the active page.",
                evidence_label=f"Page error {st or ''}".strip(),
                action_trace=["Wait for the page to finish loading."],
                dedupe_key=f"missing_page:{inv.url}",
            )
        )
        return

    page = await context.new_page()
    page.set_default_timeout(ACTION_TIMEOUT_MS)
    try:
        await page.goto(inv.url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
        try:
            await page.wait_for_load_state("networkidle", timeout=3_000)
        except Exception:
            pass
        await dismiss_overlays_and_settle(page)

        if include_static_asset_checks:
            # 1. Links check
            seen_page_links: set[str] = set()
            for idx, link in enumerate(inv.links):
                key = f"{link.href}|{link.resolved_url}"
                if key in seen_page_links:
                    continue
                seen_page_links.add(key)
                cid = f"link_{slug}_{idx}"
                href_raw = link.href.strip()
                link_name = link.text or href_raw or "unnamed link"

                if not href_raw or href_raw in {"#", "#!"}:
                    if not link.is_visible:
                        continue
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="link",
                            status="fail",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=link.selector,
                            selectors=[link.selector],
                            region="Links",
                            title=f'Link "{link_name}" goes nowhere',
                            observed_value=f"href='{href_raw}'",
                            expected_value="Valid destination page",
                            rule_severity="Medium",
                            rule_category="Functional",
                            bucket="main",
                            what_is_wrong=f'The "{link_name}" link has a blank "#" address instead of a real page.',
                            why_it_matters="Clicking it simply jumps back to the top of the page.",
                            what_should_happen=f'Clicking "{link_name}" should open its target document or page.',
                            what_actually_happens="The page stays where it is or jumps to the top.",
                            how_to_fix=f'Add the real destination web address to the "{link_name}" link.',
                            evidence_label="Empty link",
                            action_trace=[f'Click the "{link_name}" link.'],
                            dedupe_key=f"empty_link:{link_name.lower()}:{href_raw}",
                        )
                    )
                    continue

                if href_raw.lower().startswith(("mailto:", "tel:")):
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="link",
                            status="skipped",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=link.selector,
                            region="Links",
                            title=f"Contact link skipped ({href_raw.split(':', 1)[0]})",
                            observed_value=href_raw,
                        )
                    )
                    continue

                if href_raw.startswith("#") and len(href_raw) > 1:
                    target_id = href_raw[1:]
                    anchor_exists = await page.evaluate(
                        "(tid) => Boolean(document.getElementById(tid) || document.querySelector(`[name='${CSS.escape(tid)}']`))",
                        target_id,
                    )
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="link",
                            status="pass" if anchor_exists else "fail",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=link.selector,
                            selectors=[link.selector],
                            region="Links",
                            title=(
                                f'Section link "{link_name}" points to a valid section'
                                if anchor_exists
                                else f'Section link "{link_name}" points to a missing section'
                            ),
                            observed_value=f"target_exists={anchor_exists}",
                            rule_severity="Low",
                            rule_category="Functional",
                            bucket="minor",
                            what_is_wrong=f'The "{link_name}" link points to "{href_raw}", which does not exist on this page.',
                            why_it_matters="Visitors clicking this shortcut are not scrolled anywhere.",
                            what_should_happen="Clicking the link should scroll to the matching section.",
                            what_actually_happens="Nothing scrolls.",
                            how_to_fix="Update the section ID to match the link.",
                            evidence_label="Missing anchor",
                            action_trace=[f'Click the "{link_name}" link.'],
                            dedupe_key=f"broken_anchor:{inv.url}:{href_raw}",
                        )
                    )
                    continue

                if not link.resolved_url:
                    continue

                status_code, err_text, is_timeout = await _check_link_http(http_client, link.resolved_url, link_cache)
                if is_timeout or status_code in {401, 403, 429}:
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="link",
                            status="skipped",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=link.selector,
                            region="Links",
                            title=f"Link unverified ({'timed out' if is_timeout else f'blocked {status_code}'})",
                            observed_value=f"timeout={is_timeout}, status={status_code}",
                        )
                    )
                elif status_code is None or status_code >= 400:
                    if not link.is_visible:
                        continue
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="link",
                            status="fail",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=link.selector,
                            selectors=[link.selector],
                            region="Links",
                            title=f'Link "{link_name}" opens a missing page ({status_code or "error"})',
                            observed_value=f"{link.resolved_url} -> HTTP {status_code or err_text}",
                            expected_value="Working destination page",
                            http_status=status_code,
                            rule_severity="High",
                            rule_category="Functional",
                            bucket="main",
                            what_is_wrong=f'Clicking "{link_name}" leads to a broken page ({status_code or "unavailable"}).',
                            why_it_matters="Visitors hit an error page and cannot find what they clicked for.",
                            what_should_happen=f'Clicking "{link_name}" should open a working page.',
                            what_actually_happens=f'The page shows an error ({status_code or "cannot connect"}).',
                            how_to_fix=f'Update "{link_name}" to point to the correct working page or restore the missing page.',
                            evidence_label=f"Link error {status_code or ''}".strip(),
                            action_trace=[f'Click the "{link_name}" link.'],
                            dedupe_key=f"missing_page:{link.resolved_url}",
                        )
                    )
                else:
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="link",
                            status="pass",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=link.selector,
                            region="Links",
                            title=f'Link "{link_name}" works',
                            observed_value=f"HTTP {status_code}",
                        )
                    )

            # 2. Visible images check (load + alt text)
            for idx, img in enumerate(inv.images):
                if not img.is_visible:
                    continue
                cid_load = f"img_load_{slug}_{idx}"
                if not img.complete or img.natural_width == 0:
                    checks.append(
                        CheckResult(
                            check_id=cid_load,
                            check_type="image",
                            status="fail",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=img.selector,
                            selectors=[img.selector],
                            region="Images",
                            title="Image fails to load on the page",
                            observed_value=f"src={img.src}, complete={img.complete}, naturalWidth={img.natural_width}",
                            expected_value="Visible image loads cleanly",
                            rule_severity="High",
                            rule_category="Visual",
                            bucket="main",
                            what_is_wrong=f"An image ({img.src or 'picture'}) is missing and shows a broken picture placeholder.",
                            why_it_matters="Broken images make the site look unfinished and hide visual context.",
                            what_should_happen="The full picture should appear inside its card or frame.",
                            what_actually_happens="A blank broken-image icon appears instead of the picture.",
                            how_to_fix="Upload the missing image file or fix its file path.",
                            evidence_label="Broken image",
                            action_trace=["Scroll down the page and look at the image placeholders."],
                            dedupe_key=f"broken_image:{img.resolved_src or img.src}",
                        )
                    )
                else:
                    checks.append(
                        CheckResult(
                            check_id=cid_load,
                            check_type="image",
                            status="pass",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=img.selector,
                            region="Images",
                            title=f"Image loaded ({img.src})",
                            observed_value=f"{img.natural_width}x{img.natural_height}",
                        )
                    )

                cid_alt = f"img_alt_{slug}_{idx}"
                if not img.has_alt_attr or img.alt is None:
                    checks.append(
                        CheckResult(
                            check_id=cid_alt,
                            check_type="image",
                            status="fail",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=img.selector,
                            selectors=[img.selector],
                            region="Accessibility",
                            title=f"Image is missing descriptive alt text ({img.src})",
                            observed_value="alt attribute absent",
                            expected_value="Alt description provided",
                            rule_severity="Low",
                            rule_category="Accessibility",
                            bucket="minor",
                            what_is_wrong="This picture has no hidden text description for screen readers.",
                            why_it_matters="Visitors using screen readers cannot hear what the picture shows.",
                            what_should_happen="The image should carry a brief text description.",
                            what_actually_happens="Screen readers skip or announce only the file name.",
                            how_to_fix="Add a short descriptive alt label to the image.",
                            evidence_label="Missing alt text",
                            action_trace=["Inspect the image on the page for a text description."],
                            dedupe_key=f"missing_alt:{img.resolved_src or img.src}",
                        )
                    )
                else:
                    checks.append(
                        CheckResult(
                            check_id=cid_alt,
                            check_type="image",
                            status="pass",
                            page_url=inv.url,
                            screen_size="1440x900",
                            selector=img.selector,
                            region="Accessibility",
                            title=f"Image has alt text ({img.src})",
                            observed_value=f"alt='{img.alt[:60]}'",
                        )
                    )

            # 3. Console & network logs (Minor observations unless linked to a broken image)
            cid_console = f"console_{slug}"
            if inv.console_errors:
                summary = "; ".join(f"[{e.type}] {e.text}" for e in inv.console_errors[:3])
                checks.append(
                    CheckResult(
                        check_id=cid_console,
                        check_type="console",
                        status="fail",
                        page_url=inv.url,
                        screen_size="1440x900",
                        region="Browser console",
                        title="Background script error logged while opening the page",
                        observed_value=summary[:300],
                        console_error=summary[:300],
                        expected_value="No script errors",
                        rule_severity="Low",
                        rule_category="Functional",
                        bucket="minor",
                        what_is_wrong="A background script throws an error while the page loads.",
                        why_it_matters="Background script errors can break tracking or interactive features.",
                        what_should_happen="The page should load with zero background script errors.",
                        what_actually_happens="The browser records a script error in the background console.",
                        how_to_fix="Fix or safely guard the failing script before it runs.",
                        evidence_label="Script error",
                        action_trace=["Wait for the page to finish loading."],
                        dedupe_key=f"console_err:{inv.console_errors[0].text[:80]}",
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        check_id=cid_console,
                        check_type="console",
                        status="pass",
                        page_url=inv.url,
                        screen_size="1440x900",
                        region="Browser console",
                        title="No background script errors",
                        observed_value="0 errors",
                    )
                )

            cid_net = f"network_{slug}"
            if inv.network_errors:
                summary = "; ".join(f"{e.method} {e.url} ({e.failure_text})" for e in inv.network_errors[:3])
                checks.append(
                    CheckResult(
                        check_id=cid_net,
                        check_type="network",
                        status="fail",
                        page_url=inv.url,
                        screen_size="1440x900",
                        region="Background requests",
                        title="Page requested a missing file while loading",
                        observed_value=summary[:300],
                        http_status=inv.network_errors[0].status,
                        expected_value="All page files load cleanly",
                        rule_severity="Low",
                        rule_category="Functional",
                        bucket="minor",
                        what_is_wrong="One or more supporting files failed to download while opening the page.",
                        why_it_matters="Missing files can leave visuals or widgets incomplete.",
                        what_should_happen="All supporting page files should download successfully.",
                        what_actually_happens="At least one file returned an error while loading.",
                        how_to_fix="Restore or remove the reference to the missing file.",
                        evidence_label="Missing file",
                        action_trace=["Open the page and wait for all content to load."],
                        dedupe_key=f"net_err:{inv.network_errors[0].url}",
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        check_id=cid_net,
                        check_type="network",
                        status="pass",
                        page_url=inv.url,
                        screen_size="1440x900",
                        region="Background requests",
                        title="All supporting page files loaded",
                        observed_value="0 failed requests",
                    )
                )

        # 4. Layout, visibility & mobile menu checks across requested viewports
        for vp_name, width, height in viewports:
            vp_str = f"{width}x{height}"
            await page.set_viewport_size({"width": width, "height": height})
            await asyncio.sleep(0.25)
            layout = await page.evaluate(_LAYOUT_CHECK_JS)
            vis = layout["visibility"]

            # Mobile/tablet interactive navigation check (user simulation!)
            if vis["navPresent"] and vp_name in {"mobile", "tablet"}:
                cid_menu = f"menu_{slug}_{vp_str}"
                if vis["navVisible"]:
                    checks.append(
                        CheckResult(
                            check_id=cid_menu,
                            check_type="mobile_menu",
                            status="pass",
                            page_url=inv.url,
                            screen_size=vp_str,
                            region="Header navigation",
                            title=f"Menu links are visible on {vp_name} screen",
                            observed_value="Visible navigation links found",
                        )
                    )
                elif vis["menuToggleSelector"]:
                    opened, count = await _test_mobile_menu_interaction(page, vis["menuToggleSelector"])
                    if opened:
                        checks.append(
                            CheckResult(
                                check_id=cid_menu,
                                check_type="mobile_menu",
                                status="pass",
                                page_url=inv.url,
                                screen_size=vp_str,
                                selector=vis["menuToggleSelector"],
                                region="Header navigation",
                                title=f'Menu opens when tapping "{vis["menuToggleLabel"]}" on {vp_name} screen',
                                observed_value=f"{count} menu links appeared after tapping",
                            )
                        )
                        # Close menu again cleanly before layout checks
                        try:
                            await page.locator(vis["menuToggleSelector"]).first.click()
                            await asyncio.sleep(0.25)
                        except Exception:
                            pass
                    else:
                        checks.append(
                            CheckResult(
                                check_id=cid_menu,
                                check_type="mobile_menu",
                                status="fail",
                                page_url=inv.url,
                                screen_size=vp_str,
                                selector=vis["menuToggleSelector"],
                                selectors=[vis["menuToggleSelector"]],
                                region="Header navigation",
                                title=f'Menu does not open on {vp_name}s',
                                observed_value=f"Tapped menu button; visible links={count}",
                                expected_value="Usable navigation menu opens when tapped",
                                rule_severity="High",
                                rule_category="Responsive",
                                bucket="main",
                                what_is_wrong=f'Tapping the "{vis["menuToggleLabel"]}" menu button on a {format_screen_label(vp_str)} does not open a menu.',
                                why_it_matters="Visitors on smaller screens cannot navigate to other pages.",
                                what_should_happen="Tapping the menu button should reveal the site's navigation links.",
                                what_actually_happens="No menu links appear after tapping the menu button.",
                                how_to_fix="Ensure the menu button toggles the mobile navigation panel cleanly.",
                                evidence_label="Menu fails to open",
                                action_trace=[f'Tap the "{vis["menuToggleLabel"]}" menu button at the top of the page.'],
                                dedupe_key=f"broken_menu:{vp_str}:{vis['menuToggleSelector']}",
                            )
                        )
                else:
                    checks.append(
                        CheckResult(
                            check_id=cid_menu,
                            check_type="mobile_menu",
                            status="fail",
                            page_url=inv.url,
                            screen_size=vp_str,
                            selector="header",
                            selectors=["header"],
                            region="Header navigation",
                            title=f"Navigation menu is missing on {vp_name}s",
                            observed_value="Links hidden and no menu button found",
                            expected_value="Visible links or a working menu button",
                            rule_severity="High",
                            rule_category="Responsive",
                            bucket="main",
                            what_is_wrong=f"The main navigation links are hidden on a {format_screen_label(vp_str)} and there is no menu button to open them.",
                            why_it_matters="Visitors cannot reach other pages from the header.",
                            what_should_happen="Either show the navigation links or provide a working menu button.",
                            what_actually_happens="No links or menu button appear in the header.",
                            how_to_fix="Add a visible menu button for smaller screens or keep the navigation links visible.",
                            evidence_label="Missing menu",
                            action_trace=["Look at the top header bar for navigation links or a menu button."],
                            dedupe_key=f"broken_menu:{vp_str}:header",
                        )
                    )

            # Visibility checks (desktop + mobile)
            if vp_name in {"desktop", "mobile"}:
                checks.append(
                    CheckResult(
                        check_id=f"vis_h1_{slug}_{vp_str}",
                        check_type="visibility",
                        status="pass" if vis["h1Visible"] else "fail",
                        page_url=inv.url,
                        screen_size=vp_str,
                        selector="h1",
                        selectors=["header", "main"],
                        region="Top of page",
                        title="Main page title is visible" if vis["h1Visible"] else "Main page title is missing or hidden",
                        observed_value=f"h1Count={vis['h1Count']}, visible={vis['h1Visible']}",
                        expected_value="Visible main title on the page",
                        rule_severity="Medium",
                        rule_category="Accessibility",
                        bucket="main",
                        what_is_wrong="The page has no visible main title at the top.",
                        why_it_matters="Visitors cannot immediately tell what this page is about.",
                        what_should_happen="A clear main heading should be visible near the top of the page.",
                        what_actually_happens="No visible main heading appears.",
                        how_to_fix="Add a clear, visible main heading at the top of the page.",
                        evidence_label="Missing title",
                        action_trace=["Look at the top area of the page for the main heading."],
                        dedupe_key=f"vis_h1:{inv.url}",
                    )
                )
                if vis["ctaPresent"]:
                    checks.append(
                        CheckResult(
                            check_id=f"vis_cta_{slug}_{vp_str}",
                            check_type="visibility",
                            status="pass" if vis["ctaVisible"] else "fail",
                            page_url=inv.url,
                            screen_size=vp_str,
                            selector="main",
                            selectors=["main"],
                            region="Main call to action",
                            title="Main action button is visible" if vis["ctaVisible"] else "Main action button is hidden",
                            observed_value=f"ctaVisible={vis['ctaVisible']}",
                            rule_severity="Medium",
                            rule_category="Visual",
                            bucket="main",
                            what_is_wrong="The main action button is hidden on this screen size.",
                            why_it_matters="Visitors may miss how to contact you or take the next step.",
                            what_should_happen="The primary button should stay visible.",
                            what_actually_happens="The button is hidden from view.",
                            how_to_fix="Keep primary buttons visible across all screen widths.",
                            evidence_label="Hidden button",
                            action_trace=["Look for the main action button on the page."],
                            dedupe_key=f"vis_cta:{inv.url}",
                        )
                    )
                if vis["formPresent"]:
                    checks.append(
                        CheckResult(
                            check_id=f"vis_form_{slug}_{vp_str}",
                            check_type="visibility",
                            status="pass" if vis["formVisible"] else "fail",
                            page_url=inv.url,
                            screen_size=vp_str,
                            selector="form",
                            selectors=["form"],
                            region="Form",
                            title="Page form is visible" if vis["formVisible"] else "Form is hidden on this screen size",
                            observed_value=f"formVisible={vis['formVisible']}",
                            rule_severity="High",
                            rule_category="Functional",
                            bucket="main",
                            what_is_wrong="The form on this page is hidden on this screen size.",
                            why_it_matters="Visitors cannot fill out or submit the form.",
                            what_should_happen="The form should remain visible and usable.",
                            what_actually_happens="The form is hidden.",
                            how_to_fix="Show the form container across all screen sizes.",
                            evidence_label="Hidden form",
                            action_trace=["Scroll to where the form should appear."],
                            dedupe_key=f"vis_form:{inv.url}",
                        )
                    )

            # Horizontal overflow check
            cid_ovf = f"layout_overflow_{slug}_{vp_str}"
            if layout["horizontalOverflow"] and layout["offscreen"]:
                sels = [o["selector"] for o in layout["offscreen"][:2]]
                culprits = ", ".join(sels)
                checks.append(
                    CheckResult(
                        check_id=cid_ovf,
                        check_type="layout",
                        status="fail",
                        page_url=inv.url,
                        screen_size=vp_str,
                        selector=sels[0],
                        selectors=sels,
                        region="Page layout",
                        title=f"Page scrolls sideways on {vp_name} screens",
                        observed_value=f"scrollWidth={layout['scrollW']}px > clientWidth={layout['vw']}px ({culprits})",
                        expected_value=f"Fits within {layout['vw']}px width",
                        rule_severity="Medium",
                        rule_category="Responsive",
                        bucket="main",
                        what_is_wrong=f"A wide banner or block extends past the right edge on a {format_screen_label(vp_str)}.",
                        why_it_matters="Visitors have to scroll sideways and parts of the page get cut off on the right.",
                        what_should_happen="All content should fit neatly inside the screen width with no sideways scrolling.",
                        what_actually_happens=f"The page stretches to {layout['scrollW']} px wide instead of {layout['vw']} px.",
                        how_to_fix="Allow wide blocks and text rows to wrap and fit within 100% of the screen width.",
                        evidence_label="Sideways scroll",
                        action_trace=["Try scrolling left and right and look at the right edge of the content."],
                        dedupe_key=f"overflow:{vp_str}:{culprits}",
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        check_id=cid_ovf,
                        check_type="layout",
                        status="pass",
                        page_url=inv.url,
                        screen_size=vp_str,
                        region="Page layout",
                        title=f"Fits cleanly within {vp_name} screen width",
                        observed_value=f"scrollWidth={layout['scrollW']}px <= {layout['vw']}px",
                    )
                )

            # Overlapping elements check
            cid_ovl = f"layout_overlap_{slug}_{vp_str}"
            if layout["overlaps"]:
                first = layout["overlaps"][0]
                checks.append(
                    CheckResult(
                        check_id=cid_ovl,
                        check_type="layout",
                        status="fail",
                        page_url=inv.url,
                        screen_size=vp_str,
                        selector=f"{first['selectorA']} / {first['selectorB']}",
                        selectors=[first["selectorA"], first["selectorB"]],
                        region="Page layout",
                        title=f"Text and boxes overlap on {'phone' if vp_name == 'mobile' else vp_name} screens",
                        observed_value=f"{first['desc']} (overlap {first['overlapPx']})",
                        expected_value="Sections stack cleanly without overlapping",
                        rule_severity="High",
                        rule_category="Visual",
                        bucket="main",
                        what_is_wrong=f"Two content blocks overlap each other on a {format_screen_label(vp_str)}.",
                        why_it_matters="Covered text is difficult to read and nearby buttons can be hard to tap.",
                        what_should_happen="Each box or banner should stack cleanly with clear space between them.",
                        what_actually_happens="One box sits directly on top of the text block above it.",
                        how_to_fix="Remove fixed overlapping vertical offsets on narrow screens so blocks stack normally.",
                        evidence_label="Overlapping text",
                        action_trace=["Look down the page for boxes or banners covering text."],
                        dedupe_key=f"overlap:{vp_str}:{first['selectorA']}:{first['selectorB']}",
                    )
                )
            else:
                checks.append(
                    CheckResult(
                        check_id=cid_ovl,
                        check_type="layout",
                        status="pass",
                        page_url=inv.url,
                        screen_size=vp_str,
                        region="Page layout",
                        title=f"No overlapping content on {vp_name} screen",
                        observed_value="0 overlaps",
                    )
                )

            # Clipped text check
            if layout["clipped"]:
                first_clip = layout["clipped"][0]
                cid_clip = f"layout_clip_{slug}_{vp_str}"
                checks.append(
                    CheckResult(
                        check_id=cid_clip,
                        check_type="layout",
                        status="fail",
                        page_url=inv.url,
                        screen_size=vp_str,
                        selector=first_clip["selector"],
                        selectors=[first_clip["selector"]],
                        region="Typography",
                        title=f"Text is cut off on {vp_name} screens",
                        observed_value=f"'{first_clip['text']}' clipped ({first_clip['scrollWidth']}x{first_clip['scrollHeight']} inside {first_clip['clientWidth']}x{first_clip['clientHeight']})",
                        expected_value="Full text visible without cutting off",
                        rule_severity="Medium",
                        rule_category="Visual",
                        bucket="main",
                        what_is_wrong=f'Some text ("{first_clip["text"][:40]}") is cut off by the edge of its box.',
                        why_it_matters="Visitors cannot read the full label or message.",
                        what_should_happen="Text should wrap onto a new line or have enough space to display completely.",
                        what_actually_happens="The text gets cut off inside its box.",
                        how_to_fix="Allow the text container to grow or wrap onto multiple lines.",
                        evidence_label="Cut-off text",
                        action_trace=[f'Look for the "{first_clip["text"][:30]}" text box and check if the words are cut off.'],
                        dedupe_key=f"clipped:{vp_str}:{first_clip['selector']}",
                    )
                )

            # Small tap targets (Minor observation)
            if vp_name in {"tablet", "mobile"}:
                cid_tap = f"layout_tap_{slug}_{vp_str}"
                if layout["smallTargets"]:
                    first_tap = layout["smallTargets"][0]
                    checks.append(
                        CheckResult(
                            check_id=cid_tap,
                            check_type="layout",
                            status="fail",
                            page_url=inv.url,
                            screen_size=vp_str,
                            selector=first_tap["selector"],
                            selectors=[first_tap["selector"]],
                            region="Touch targets",
                            title=f"Small button or link target ({first_tap['size']}) on {vp_name}",
                            observed_value=f"'{first_tap['text']}' size={first_tap['size']}",
                            expected_value="At least 32x32 px",
                            rule_severity="Low",
                            rule_category="Accessibility",
                            bucket="minor",
                            what_is_wrong=f'A button or link ("{first_tap["text"] or "control"}") is smaller than recommended for touch screens.',
                            why_it_matters="Small tap targets can be slightly harder to press cleanly with a finger.",
                            what_should_happen="Buttons and links on touch screens should have comfortable padding.",
                            what_actually_happens=f'The control measures {first_tap["size"]}.',
                            how_to_fix="Add padding around the button or link so it is easier to tap.",
                            evidence_label="Small tap target",
                            action_trace=["Try tapping the highlighted button or link on a touch screen."],
                            dedupe_key=f"small_tap:{vp_str}:{first_tap['selector']}",
                        )
                    )
                else:
                    checks.append(
                        CheckResult(
                            check_id=cid_tap,
                            check_type="layout",
                            status="pass",
                            page_url=inv.url,
                            screen_size=vp_str,
                            region="Touch targets",
                            title=f"Touch buttons are comfortable size on {vp_name}",
                            observed_value="All >= 32x32px",
                        )
                    )
    finally:
        await page.close()


async def _run_deeper_interactive_checks(
    context: BrowserContext,
    pages: list[PageInventory],
    checks: list[CheckResult],
) -> None:
    """Explore dropdowns, accordions, tabs, and mid-page scroll layout on 1280x720 when < 4 main issues found."""
    for inv in pages[:4]:
        if inv.load_error or (inv.status_code is not None and inv.status_code >= 400):
            continue
        slug = page_slug(inv.url)
        page = await context.new_page()
        page.set_default_timeout(ACTION_TIMEOUT_MS)
        try:
            await page.goto(inv.url, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
            await dismiss_overlays_and_settle(page)
            # Check laptop 1280x720 layout
            await page.set_viewport_size({"width": 1280, "height": 720})
            await asyncio.sleep(0.2)
            layout = await page.evaluate(_LAYOUT_CHECK_JS)
            if layout["horizontalOverflow"] and layout["offscreen"]:
                sels = [o["selector"] for o in layout["offscreen"][:2]]
                checks.append(
                    CheckResult(
                        check_id=f"layout_overflow_{slug}_1280x720",
                        check_type="layout",
                        status="fail",
                        page_url=inv.url,
                        screen_size="1280x720",
                        selector=sels[0],
                        selectors=sels,
                        region="Page layout",
                        title="Page scrolls sideways on laptop screens",
                        observed_value=f"scrollWidth={layout['scrollW']}px > clientWidth={layout['vw']}px",
                        rule_severity="Medium",
                        rule_category="Responsive",
                        bucket="main",
                        what_is_wrong="Part of the page extends past the right edge on a laptop screen (1280 px wide).",
                        why_it_matters="Visitors see unwanted sideways scrolling on smaller laptops.",
                        what_should_happen="All content should fit inside the laptop screen width.",
                        what_actually_happens=f"The page stretches to {layout['scrollW']} px wide.",
                        how_to_fix="Allow wide sections to resize within 100% of the screen width.",
                        evidence_label="Sideways scroll",
                        action_trace=["Check the right edge of the page at 1280 px width."],
                        dedupe_key=f"overflow:1280x720:{','.join(sels)}",
                    )
                )
            # Test <details> / [aria-expanded] interactive disclosures
            disclosures = await page.locator("details > summary").all()
            for idx, disc in enumerate(disclosures[:3]):
                if not await disc.is_visible():
                    continue
                parent_open_before = await disc.evaluate("s => s.parentElement.hasAttribute('open')")
                await disc.click()
                await asyncio.sleep(0.2)
                parent_open_after = await disc.evaluate("s => s.parentElement.hasAttribute('open')")
                cid = f"disc_{slug}_{idx}"
                if parent_open_after == parent_open_before:
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="button",
                            status="fail",
                            page_url=inv.url,
                            screen_size="1280x720",
                            selector=f"details:nth-of-type({idx+1}) > summary",
                            selectors=[f"details:nth-of-type({idx+1}) > summary"],
                            region="Expandable section",
                            title="Expandable section does not open when clicked",
                            observed_value="open state unchanged",
                            rule_severity="Medium",
                            rule_category="Functional",
                            bucket="main",
                            what_is_wrong="Clicking an expandable item does not reveal its hidden details.",
                            why_it_matters="Visitors cannot read the hidden answer or information.",
                            what_should_happen="Clicking should open or close the section.",
                            what_actually_happens="The section stays unchanged.",
                            how_to_fix="Fix the click handler or native toggle behavior on the section.",
                            evidence_label="Toggle stuck",
                            action_trace=["Click the expandable section heading."],
                            dedupe_key=f"disc_{inv.url}_{idx}",
                        )
                    )
                else:
                    checks.append(
                        CheckResult(
                            check_id=cid,
                            check_type="button",
                            status="pass",
                            page_url=inv.url,
                            screen_size="1280x720",
                            region="Expandable section",
                            title="Expandable section toggles cleanly",
                            observed_value="State changed",
                        )
                    )
        except Exception:
            pass
        finally:
            await page.close()


async def run_testing_engine(
    browser: Browser,
    pages: list[PageInventory],
    run_dir: Path,
    allow_form_submission: bool,
    start_url: str = "",
    max_pages: int = 8,
    max_depth: int = 2,
    on_progress: TesterProgressCallback | None = None,
) -> tuple[list[CheckResult], int, int, int, bool]:
    """
    Execute Stage 2 candidate discovery, deeper exploration if needed, and fresh-context verification.

    Returns (checks, candidates_found, candidates_verified, candidates_rejected, deeper_pass_triggered).
    """
    evidence_dir = run_dir / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    checks: list[CheckResult] = []
    link_cache: dict[str, tuple[int | None, str, bool]] = {}

    context = await browser.new_context(viewport={"width": VIEWPORTS[0][1], "height": VIEWPORTS[0][2]})
    http_client = httpx.AsyncClient(
        follow_redirects=True,
        timeout=LINK_HTTP_TIMEOUT_S,
        headers={"User-Agent": "SiteSentinelQA/1.0"},
    )

    deeper_pass = False
    try:
        for inv in pages:
            if on_progress:
                await on_progress("Checking links, images, menus & layout", inv.url, len(checks), "")
            await _run_page_checks_for_viewports(
                context, inv, VIEWPORTS, http_client, link_cache, checks, include_static_asset_checks=True
            )
            if not inv.load_error and (inv.status_code is None or inv.status_code < 400):
                await _run_button_checks(context, inv, checks)
                if inv.forms:
                    await _run_form_checks(context, inv, allow_form_submission, checks)

        # Deeper pass if < 4 distinct main candidates were found
        main_cand_keys = {c.dedupe_key for c in checks if c.status == "fail" and c.bucket == "main"}
        if len(main_cand_keys) < 4 and start_url:
            deeper_pass = True
            if on_progress:
                await on_progress("Running deeper inspection pass", start_url, len(checks), "")
            extra_cap = min(14, max_pages + 4)
            prev_len = len(pages)
            if extra_cap > prev_len:
                extended = await crawl_site(
                    browser=browser,
                    start_url=start_url,
                    run_dir=run_dir,
                    max_pages=extra_cap,
                    max_depth=max_depth,
                    existing_pages=pages,
                )
                for new_inv in extended[prev_len:]:
                    pages.append(new_inv)
                    await _run_page_checks_for_viewports(
                        context, new_inv, VIEWPORTS, http_client, link_cache, checks, include_static_asset_checks=True
                    )
                    if not new_inv.load_error and (new_inv.status_code is None or new_inv.status_code < 400):
                        await _run_button_checks(context, new_inv, checks)
                        if new_inv.forms:
                            await _run_form_checks(context, new_inv, allow_form_submission, checks)
            await _run_deeper_interactive_checks(context, pages, checks)

        # Second-pass fresh-context verification of every candidate failure
        candidate_indices = [idx for idx, c in enumerate(checks) if c.status == "fail"]
        candidates_found = len(candidate_indices)
        candidates_verified = 0
        candidates_rejected = 0

        if on_progress and candidates_found > 0:
            await on_progress(
                "Verifying candidates in fresh browser sessions",
                pages[0].url if pages else start_url,
                len(checks),
                "",
            )

        for idx in candidate_indices:
            cand = checks[idx]
            verified_chk = await _verify_candidate_in_fresh_context(
                browser=browser,
                cand=cand,
                http_client=http_client,
                allow_form_submission=allow_form_submission,
                run_dir=run_dir,
                evidence_dir=evidence_dir,
            )
            checks[idx] = verified_chk
            if verified_chk.status == "fail" and verified_chk.verified:
                candidates_verified += 1
            else:
                candidates_rejected += 1
    finally:
        await http_client.aclose()
        await context.close()

    return checks, candidates_found, candidates_verified, candidates_rejected, deeper_pass


def merge_failed_checks_into_issues(checks: list[CheckResult]) -> list[IssueItem]:
    """Merge verified failed checks by root cause across pages and screen sizes."""
    verified_fails = [c for c in checks if c.status == "fail" and c.verified]

    # Collect broken image URLs so matching network_err checks merge into the same root cause
    broken_img_urls = {
        c.dedupe_key.split("broken_image:", 1)[1]
        for c in verified_fails
        if c.check_type == "image" and c.dedupe_key.startswith("broken_image:")
    }

    grouped: dict[str, list[CheckResult]] = {}
    for chk in verified_fails:
        if chk.check_type == "network":
            net_url = chk.dedupe_key.split("net_err:", 1)[1] if chk.dedupe_key.startswith("net_err:") else ""
            if net_url in broken_img_urls:
                # Fold network error into the corresponding broken_image root cause
                grouped.setdefault(f"broken_image:{net_url}", []).append(chk)
                continue
        key = chk.dedupe_key or f"{chk.check_type}:{chk.page_url}:{chk.title}"
        grouped.setdefault(key, []).append(chk)

    issues: list[IssueItem] = []
    for idx, (_key, items) in enumerate(grouped.items(), start=1):
        # Prefer link check over direct 404 navigation check when merged under missing_page:<url>
        items_sorted = sorted(items, key=lambda c: 0 if c.check_type != "navigation" else 1)
        primary = items_sorted[0]
        affected_pages = list(dict.fromkeys(i.page_url for i in items_sorted))
        affected_sizes = list(dict.fromkeys(i.screen_size for i in items_sorted))
        affected_labels = list(dict.fromkeys(format_screen_label(s) for s in affected_sizes))
        ss = next((i.evidence_screenshot for i in items_sorted if i.evidence_screenshot), "")
        before_ss = next((i.before_screenshot for i in items_sorted if i.before_screenshot), "")
        after_ss = next((i.after_screenshot for i in items_sorted if i.after_screenshot), "")
        steps = build_manual_steps(primary.page_url, primary.screen_size, primary.action_trace)
        where_str = primary.where_on_page or "main section of the page"

        what_wrong = primary.what_is_wrong or primary.observed_value
        why_matters = primary.why_it_matters or "Visitors experience a broken or confusing step on the page."
        how_fix = primary.how_to_fix or "Resolve the underlying page defect."

        issues.append(
            IssueItem(
                issue_id=f"ISS-{idx:03d}",
                source="code_check",
                bucket=primary.bucket,
                badge=None,
                title=primary.title,
                category=primary.rule_category,
                severity=primary.rule_severity,
                severity_reason=f"Based on verified visitor impact ({primary.rule_severity}).",
                what_is_wrong=what_wrong,
                why_it_matters=why_matters,
                where_on_page=where_str,
                steps_to_check=steps,
                what_should_happen=primary.what_should_happen or "The page feature should work cleanly.",
                what_actually_happens=primary.what_actually_happens or primary.observed_value,
                how_to_fix=how_fix,
                explanation=what_wrong,
                user_impact=why_matters,
                suggested_fix=how_fix,
                confidence=1.0,
                page_url=primary.page_url,
                affected_pages=affected_pages,
                screen_size=primary.screen_size,
                affected_screen_sizes=affected_sizes,
                affected_screen_labels=affected_labels,
                selector=primary.selector,
                region=primary.region,
                observed_value=primary.observed_value,
                technical_details=TechnicalDetails(
                    selector=primary.selector,
                    observed_value=primary.observed_value,
                    http_status=primary.http_status,
                    console_error=primary.console_error,
                ),
                screenshot_path=ss,
                before_screenshot_path=before_ss,
                after_screenshot_path=after_ss,
                occurrences=len(items_sorted),
                ai_triaged=False,
                action_trace=primary.action_trace,
            )
        )

    # Sort main issues first by priority: Functional core > Visual/Responsive > Minor
    sev_rank = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}
    bucket_rank = {"main": 0, "minor": 1}
    cat_rank = {"Functional": 0, "Responsive": 1, "Visual": 2, "Accessibility": 3, "Content": 4}
    issues.sort(
        key=lambda i: (
            bucket_rank.get(i.bucket, 1),
            sev_rank.get(i.severity, 9),
            cat_rank.get(i.category, 9),
            i.issue_id,
        )
    )
    for num, iss in enumerate(issues, start=1):
        iss.issue_id = f"ISS-{num:03d}"
    return issues
