# Demo Site Known Intentional Bugs (`Vanguard Digital`)

> Note: Automated QA agents must NEVER read or reference this file during inspection. It exists solely as ground truth for human/evaluator verification.

## Page Inventory & Intentional Defects

1. **Home (`/`)**
   - **Broken / Missing Image**: Case study card `"FinPulse Analytics"` references `/static/img/missing-case-study.png`, which returns HTTP `404` and renders with `naturalWidth === 0`.
   - **Image Missing `alt` Attribute**: The studio showcase image (`/static/img/studio-showcase.svg`) omits the `alt` attribute.
   - **Dead Button**: `"Download Agency Deck"` (`#btn-download-deck`) has no click handler and produces no URL change, DOM change, network request, dialog, or visible reaction.
   - **JavaScript Console Error**: Inline analytics initialization script logs a `console.error` and throws an uncaught `TypeError` on page load (`window.__analyticsConfig.trackInit()`).
   - **Mobile Horizontal Overflow (`375x812`)**: `.promo-ribbon` forces `width: 460px` on viewports `<= 600px`, causing horizontal overflow (`scrollWidth > clientWidth`).
   - **Mobile Overlapping Elements (`375x812`)**: `.floating-stat-badge` uses `position: absolute; top: -68px; left: 12px; right: 12px;` inside `.hero-visual` on narrow viewports, overlapping `.promo-ribbon`.

2. **Services (`/services`)**
   - **404 Link**: `"View 2025 Rate Card"` links to `/pricing-legacy`, which returns HTTP `404`.
   - **Empty / Placeholder `#` Link**: `"Download Service Brochure"` uses `href="#"` and navigates nowhere.

3. **About (`/about`)**
   - **Clean Control Page (0 Intentional Bugs)**: Valid headings, navigation, accessible images with `alt` text, working interactive team-value tabs, responsive layout across desktop/tablet/mobile, zero console or network errors.

4. **Contact (`/contact`)**
   - **Contact Form Submit Returns HTTP 500**: Submitting valid form data sends `POST /api/contact`, which returns HTTP `500 Internal Server Error` and displays a server failure banner.
