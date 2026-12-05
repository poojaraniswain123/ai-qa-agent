/* SiteSentinel QA Dashboard Logic */
(() => {
  let demoUrl = "http://127.0.0.1:8001";
  let currentReport = null;
  let activeRunId = null;
  let cachedRecentRuns = [];
  let pollTimer = null;
  let toastTimer = null;

  const els = {
    themeToggle: document.getElementById("theme-toggle"),
    geminiPill: document.getElementById("gemini-status-pill"),
    demoBtn: document.getElementById("demo-btn"),
    runForm: document.getElementById("run-form"),
    targetUrl: document.getElementById("target-url"),
    maxPages: document.getElementById("max-pages"),
    formSubmitMode: document.getElementById("form-submit-mode"),
    aiEnabled: document.getElementById("ai-enabled"),
    slowMotion: document.getElementById("slow-motion"),
    runBtn: document.getElementById("run-btn"),
    formError: document.getElementById("form-error"),
    progressPanel: document.getElementById("progress-panel"),
    progStage: document.getElementById("prog-stage"),
    progMessage: document.getElementById("prog-message"),
    progPage: document.getElementById("prog-page"),
    progPages: document.getElementById("prog-pages"),
    progChecks: document.getElementById("prog-checks"),
    progScreenshot: document.getElementById("prog-screenshot"),
    progScreenshotEmpty: document.getElementById("prog-screenshot-empty"),
    emptyState: document.getElementById("empty-state"),
    resultsSection: document.getElementById("results-section"),
    aiNoticeBanner: document.getElementById("ai-notice-banner"),
    runErrorBanner: document.getElementById("run-error-banner"),
    resTargetUrl: document.getElementById("res-target-url"),
    resMeta: document.getElementById("res-meta"),
    dlHtml: document.getElementById("dl-html"),
    dlPdf: document.getElementById("dl-pdf"),
    dlJson: document.getElementById("dl-json"),
    resScore: document.getElementById("res-score"),
    resGrade: document.getElementById("res-grade"),
    resFormula: document.getElementById("res-formula"),
    resVerifyNote: document.getElementById("res-verify-note"),
    totTotal: document.getElementById("tot-total"),
    totPassed: document.getElementById("tot-passed"),
    totFailed: document.getElementById("tot-failed"),
    totSkipped: document.getElementById("tot-skipped"),
    severityChart: document.getElementById("severity-chart"),
    issuesCount: document.getElementById("issues-count"),
    filterSeverity: document.getElementById("filter-severity"),
    filterCategory: document.getElementById("filter-category"),
    filterSearch: document.getElementById("filter-search"),
    issuesList: document.getElementById("issues-list"),
    minorSection: document.getElementById("minor-section"),
    minorCount: document.getElementById("minor-count"),
    minorList: document.getElementById("minor-list"),
    comparePageSelect: document.getElementById("compare-page-select"),
    viewportCompare: document.getElementById("viewport-compare"),
    pagesTbody: document.getElementById("pages-tbody"),
    recentRuns: document.getElementById("recent-runs"),
    recentRunsStatus: document.getElementById("recent-runs-status"),
    refreshRunsBtn: document.getElementById("refresh-runs-btn"),
    lightbox: document.getElementById("lightbox"),
    lightboxTitle: document.getElementById("lightbox-title"),
    lightboxImg: document.getElementById("lightbox-img"),
    lightboxClose: document.getElementById("lightbox-close"),
    zoomToggle: document.getElementById("zoom-toggle"),
    toastBanner: document.getElementById("toast-banner"),
    toastMessage: document.getElementById("toast-message"),
    toastAction: document.getElementById("toast-action"),
  };

  function escapeHtml(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    els.themeToggle.textContent = theme === "dark" ? "Light Mode" : "Dark Mode";
    localStorage.setItem("ss_theme", theme);
  }
  applyTheme(localStorage.getItem("ss_theme") || "light");
  els.themeToggle.addEventListener("click", () => {
    const curr = document.documentElement.getAttribute("data-theme");
    applyTheme(curr === "dark" ? "light" : "dark");
  });

  function openLightbox(src, title) {
    els.lightboxImg.src = src;
    els.lightboxImg.classList.remove("zoomed");
    els.zoomToggle.textContent = "Toggle Zoom (100%)";
    els.lightboxTitle.textContent = title || "Evidence Screenshot";
    els.lightbox.hidden = false;
  }
  els.lightboxClose.addEventListener("click", () => { els.lightbox.hidden = true; });
  els.lightbox.addEventListener("click", (e) => { if (e.target === els.lightbox) els.lightbox.hidden = true; });
  els.zoomToggle.addEventListener("click", () => {
    const z = els.lightboxImg.classList.toggle("zoomed");
    els.zoomToggle.textContent = z ? "Fit to Window" : "Toggle Zoom (100%)";
  });

  async function loadHealth() {
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      demoUrl = data.demo_url || demoUrl;
      els.geminiPill.textContent = data.gemini_configured
        ? `AI Ready (${data.gemini_model})`
        : "AI Key Not Set (Fallback Ready)";
    } catch {
      els.geminiPill.textContent = "Server Connected";
    }
  }

  function scrollToPanel(panelEl) {
    if (!panelEl) return;
    requestAnimationFrame(() => {
      const topbar = document.querySelector(".topbar");
      const offset = (topbar ? topbar.offsetHeight : 68) + 16;
      const rect = panelEl.getBoundingClientRect();
      const targetY = Math.max(0, window.scrollY + rect.top - offset);
      window.scrollTo({ top: targetY, behavior: "smooth" });
    });
  }

  function flashSummaryBar() {
    const bar = document.querySelector("#results-section .summary-bar");
    if (!bar) return;
    bar.classList.remove("just-loaded");
    void bar.offsetWidth;
    bar.classList.add("just-loaded");
    setTimeout(() => bar.classList.remove("just-loaded"), 2200);
  }

  function showToast(message, scrollTarget) {
    if (!els.toastBanner || !els.toastMessage) return;
    els.toastMessage.textContent = message;
    if (els.toastAction) {
      els.toastAction.hidden = !scrollTarget;
      els.toastAction.onclick = () => {
        if (scrollTarget) scrollToPanel(scrollTarget);
        els.toastBanner.hidden = true;
      };
    }
    els.toastBanner.hidden = false;
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      els.toastBanner.hidden = true;
    }, 4500);
  }

  function setUrlRunParam(runId) {
    try {
      const url = new URL(window.location.href);
      if (runId) {
        url.searchParams.set("run", runId);
      } else {
        url.searchParams.delete("run");
      }
      window.history.replaceState(null, "", url.toString());
    } catch {
      // ignore history errors
    }
  }

  function formatRunTimestamp(startedAt, runId) {
    let dt = null;
    if (startedAt) {
      const parsed = new Date(startedAt);
      if (!Number.isNaN(parsed.getTime())) dt = parsed;
    }
    if (!dt && runId) {
      const m = /^run_(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_/.exec(runId);
      if (m) {
        dt = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6])));
      }
    }
    if (!dt) return "";
    return dt.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      year: "numeric",
      hour: "numeric",
      minute: "2-digit",
    });
  }

  function formatStatusLabel(status) {
    const s = String(status || "").toLowerCase();
    if (s === "completed") return "Completed";
    if (s === "running") return "Running";
    if (s === "failed") return "Failed";
    if (s === "queued") return "Queued";
    return status || "Unknown";
  }

  function renderRecentRunsList() {
    const runs = cachedRecentRuns || [];
    if (!runs.length) {
      els.recentRuns.innerHTML = `<p class="muted">No previous runs saved yet.</p>`;
      return;
    }

    els.recentRuns.innerHTML = runs
      .map((r) => {
        const isActive = Boolean(activeRunId && r.run_id === activeRunId);
        const statusCls = `run-status-${String(r.status || "unknown").toLowerCase()}`;
        const formattedDate = formatRunTimestamp(r.started_at, r.run_id);
        const issueLabel = typeof r.issue_count === "number"
          ? `${r.issue_count} ${r.issue_count === 1 ? "issue" : "issues"}`
          : "";
        const scoreLabel = r.score !== null && r.score !== undefined
          ? `Score ${r.score} (${r.grade})`
          : "";
        const metaParts = [formattedDate, scoreLabel, issueLabel, r.run_id].filter(Boolean);

        return `
          <div class="recent-run-row${isActive ? " is-active" : ""}">
            <div class="recent-run-info">
              <div class="recent-run-title-row">
                <strong>${escapeHtml(r.target_url || "Audit Run")}</strong>
                <span class="badge ${escapeHtml(statusCls)}">${escapeHtml(formatStatusLabel(r.status))}</span>
                ${isActive ? `<span class="badge badge-viewing">Viewing</span>` : ""}
              </div>
              <div class="muted small recent-run-meta">${metaParts.map(escapeHtml).join(" • ")}</div>
            </div>
            <button type="button" class="btn ${isActive ? "btn-primary" : "btn-secondary"} load-run-btn" data-run-id="${escapeHtml(r.run_id)}">
              ${isActive ? "View Top ↑" : "View Report"}
            </button>
          </div>
        `;
      })
      .join("");

    els.recentRuns.querySelectorAll(".load-run-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const runId = btn.dataset.runId;
        if (activeRunId === runId && currentReport && !els.resultsSection.hidden) {
          scrollToPanel(els.resultsSection);
          flashSummaryBar();
          showToast(`Viewing report for ${currentReport.target_url}`, els.resultsSection);
          return;
        }
        fetchAndRenderRun(runId, { scroll: true, buttonEl: btn });
      });
    });
  }

  async function loadRecentRuns(options = {}) {
    const manual = Boolean(options && options.manual);
    els.refreshRunsBtn.disabled = true;
    els.refreshRunsBtn.textContent = "Refreshing...";
    if (manual && els.recentRunsStatus) {
      els.recentRunsStatus.textContent = "Checking saved runs...";
    }

    try {
      const res = await fetch("/api/runs", { cache: "no-store" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      cachedRecentRuns = data.runs || [];
      renderRecentRunsList();

      if (els.recentRunsStatus) {
        const nowStr = new Date().toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit", second: "2-digit" });
        els.recentRunsStatus.textContent = `Updated ${nowStr} (${cachedRecentRuns.length} ${cachedRecentRuns.length === 1 ? "run" : "runs"})`;
      }

      if (manual && activeRunId) {
        const activeMeta = cachedRecentRuns.find((r) => r.run_id === activeRunId);
        if (activeMeta && (!currentReport || activeMeta.status !== currentReport.status)) {
          await fetchAndRenderRun(activeRunId, { scroll: false });
        }
      }
    } catch {
      if (els.recentRunsStatus) {
        els.recentRunsStatus.textContent = "Unable to refresh runs. Check server connection.";
      }
    } finally {
      els.refreshRunsBtn.disabled = false;
      els.refreshRunsBtn.textContent = "Refresh";
    }
  }

  async function startRun(urlOverride) {
    els.formError.hidden = true;
    const rawUrl = (urlOverride || els.targetUrl.value).trim();
    if (!rawUrl) {
      els.formError.textContent = "Please enter a valid website URL (http:// or https://).";
      els.formError.hidden = false;
      return;
    }

    const submitMode = els.formSubmitMode.value;
    const payload = {
      url: rawUrl,
      max_pages: parseInt(els.maxPages.value, 10) || 8,
      max_depth: 2,
      allow_form_submission: submitMode === "auto" ? null : submitMode === "true",
      ai_enabled: els.aiEnabled.checked,
      slow_mo_ms: els.slowMotion.checked ? 400 : 0,
    };

    els.runBtn.disabled = true;
    els.demoBtn.disabled = true;

    try {
      const res = await fetch("/api/runs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        els.formError.textContent = data.detail || "Unable to start QA run.";
        els.formError.hidden = false;
        els.runBtn.disabled = false;
        els.demoBtn.disabled = false;
        return;
      }

      els.emptyState.hidden = true;
      els.resultsSection.hidden = true;
      els.progressPanel.hidden = false;
      els.progStage.textContent = "Starting";
      els.progMessage.textContent = "Launching browser...";
      els.progScreenshot.hidden = true;
      els.progScreenshotEmpty.hidden = false;

      if (pollTimer) clearInterval(pollTimer);
      pollProgress(data.run_id);
      pollTimer = setInterval(() => pollProgress(data.run_id), 1200);
    } catch (err) {
      els.formError.textContent = `Request failed: ${err.message}`;
      els.formError.hidden = false;
      els.runBtn.disabled = false;
      els.demoBtn.disabled = false;
    }
  }

  async function pollProgress(runId) {
    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(runId)}/progress`);
      if (!res.ok) return;
      const p = await res.json();
      els.progStage.textContent = p.stage;
      els.progMessage.textContent = p.message || p.stage;
      els.progPage.textContent = `Current page: ${p.current_page || "—"}`;
      els.progPages.textContent = String(p.pages_crawled ?? 0);
      els.progChecks.textContent = String(p.checks_completed ?? 0);
      if (p.latest_screenshot) {
        els.progScreenshot.src = `/api/runs/${encodeURIComponent(runId)}/files/${p.latest_screenshot}`;
        els.progScreenshot.hidden = false;
        els.progScreenshotEmpty.hidden = true;
      }
      if (p.status === "completed" || p.status === "failed") {
        clearInterval(pollTimer);
        pollTimer = null;
        els.runBtn.disabled = false;
        els.demoBtn.disabled = false;
        await fetchAndRenderRun(runId, { scroll: true });
        await loadRecentRuns();
      }
    } catch {
      // retry next tick
    }
  }

  async function fetchAndRenderRun(runId, options = {}) {
    const scroll = Boolean(options && options.scroll);
    const btnEl = options && options.buttonEl ? options.buttonEl : null;
    const prevBtnText = btnEl ? btnEl.textContent : "";

    if (btnEl) {
      btnEl.disabled = true;
      btnEl.textContent = "Loading...";
    }

    try {
      const res = await fetch(`/api/runs/${encodeURIComponent(runId)}`, { cache: "no-store" });
      if (!res.ok) return;
      const report = await res.json();

      if (res.status === 202 && report.progress) {
        activeRunId = runId;
        setUrlRunParam(runId);
        els.emptyState.hidden = true;
        els.resultsSection.hidden = true;
        els.progressPanel.hidden = false;
        if (pollTimer) clearInterval(pollTimer);
        pollProgress(runId);
        pollTimer = setInterval(() => pollProgress(runId), 1200);
        renderRecentRunsList();
        if (scroll) {
          scrollToPanel(els.progressPanel);
          showToast("Run is still in progress — showing live status at the top.", els.progressPanel);
        }
        return;
      }

      if (!report.totals) return;
      activeRunId = report.run_id;
      currentReport = report;
      setUrlRunParam(report.run_id);
      renderReport(report);
      renderRecentRunsList();
      if (scroll) {
        scrollToPanel(els.resultsSection);
        flashSummaryBar();
        showToast(`Opened report at the top for ${report.target_url}`, els.resultsSection);
      }
    } finally {
      if (btnEl && btnEl.isConnected) {
        btnEl.disabled = false;
        btnEl.textContent = prevBtnText;
      }
    }
  }

  function renderIssueCard(iss, runId) {
    const fileBase = `/api/runs/${encodeURIComponent(runId)}/files/`;
    const mainImg = iss.screenshot_path ? fileBase + iss.screenshot_path : "";
    const beforeImg = iss.before_screenshot_path ? fileBase + iss.before_screenshot_path : "";
    const afterImg = iss.after_screenshot_path ? fileBase + iss.after_screenshot_path : "";
    const stepsHtml = (iss.steps_to_check || []).map((s) => `<li>${escapeHtml(s)}</li>`).join("");
    const screensText = (iss.affected_screen_labels && iss.affected_screen_labels.length)
      ? iss.affected_screen_labels.join(", ")
      : (iss.affected_screen_sizes || [iss.screen_size]).join(", ");
    const tech = iss.technical_details || {};

    let evidenceBlock = `<div class="empty-preview">No screenshot captured</div>`;
    if (beforeImg && afterImg) {
      evidenceBlock = `
        <div class="before-after-grid">
          <button type="button" class="evidence-btn" data-src="${escapeHtml(beforeImg)}" data-title="${escapeHtml(iss.title)} — Before">
            <img src="${escapeHtml(beforeImg)}" alt="Before action for ${escapeHtml(iss.title)}">
            <div class="evidence-cap">Before (click to zoom)</div>
          </button>
          <button type="button" class="evidence-btn" data-src="${escapeHtml(afterImg)}" data-title="${escapeHtml(iss.title)} — After">
            <img src="${escapeHtml(afterImg)}" alt="After action for ${escapeHtml(iss.title)}">
            <div class="evidence-cap">After (click to zoom)</div>
          </button>
        </div>`;
    } else if (mainImg) {
      evidenceBlock = `
        <button type="button" class="evidence-btn" data-src="${escapeHtml(mainImg)}" data-title="${escapeHtml(iss.title)}">
          <img src="${escapeHtml(mainImg)}" alt="Evidence screenshot for ${escapeHtml(iss.title)}">
          <div class="evidence-cap">Click to zoom evidence</div>
        </button>`;
    }

    return `
      <article class="issue-card">
        <div class="issue-head">
          <span class="badge sev-${escapeHtml(iss.severity)}">${escapeHtml(iss.severity)}</span>
          <span class="badge badge-cat">${escapeHtml(iss.category)}</span>
          ${iss.badge ? `<span class="badge badge-ai">${escapeHtml(iss.badge)}</span>` : ""}
          <strong>${escapeHtml(iss.issue_id)}: ${escapeHtml(iss.title)}</strong>
        </div>
        <div class="issue-body">
          <div class="issue-details">
            <p><strong>What is wrong:</strong> ${escapeHtml(iss.what_is_wrong || iss.explanation)}</p>
            <p><strong>Why it matters to a visitor:</strong> ${escapeHtml(iss.why_it_matters || iss.user_impact)}</p>
            <div class="issue-meta">
              <div><strong>Where:</strong> ${escapeHtml(iss.where_on_page || iss.region || "Main page area")}</div>
              <div><strong>Page(s):</strong> ${escapeHtml((iss.affected_pages && iss.affected_pages.length ? iss.affected_pages : [iss.page_url]).join(", "))} ${iss.occurrences > 1 ? `(${iss.occurrences} merged checks)` : ""}</div>
              <div><strong>Screen size(s):</strong> ${escapeHtml(screensText)}</div>
            </div>
            <div style="margin: 10px 0;">
              <strong>How to check it yourself:</strong>
              <ol class="steps-ol">${stepsHtml}</ol>
            </div>
            <p><strong>What should happen:</strong> ${escapeHtml(iss.what_should_happen)}</p>
            <p><strong>What actually happens:</strong> ${escapeHtml(iss.what_actually_happens || iss.observed_value)}</p>
            <p><strong>How to fix it:</strong> ${escapeHtml(iss.how_to_fix || iss.suggested_fix)}</p>
            <details class="tech-details">
              <summary>Technical details for developers</summary>
              <div class="tech-body">
                <div><strong>Selector:</strong> <code>${escapeHtml(tech.selector || iss.selector || "N/A")}</code></div>
                <div><strong>Observed value:</strong> ${escapeHtml(tech.observed_value || iss.observed_value)}</div>
                ${tech.http_status ? `<div><strong>HTTP status:</strong> ${escapeHtml(tech.http_status)}</div>` : ""}
                ${tech.console_error ? `<div><strong>Console error:</strong> <code>${escapeHtml(tech.console_error)}</code></div>` : ""}
              </div>
            </details>
          </div>
          <div>${evidenceBlock}</div>
        </div>
      </article>
    `;
  }

  function renderReport(report) {
    els.emptyState.hidden = true;
    els.progressPanel.hidden = true;
    els.resultsSection.hidden = false;

    els.resTargetUrl.textContent = report.target_url;
    els.resMeta.textContent = `Run ${report.run_id} • ${report.pages.length} page(s) tested • AI: ${report.ai_status}`;

    els.dlHtml.href = `/api/runs/${encodeURIComponent(report.run_id)}/report/html`;
    els.dlPdf.href = `/api/runs/${encodeURIComponent(report.run_id)}/report/pdf`;
    els.dlJson.href = `/api/runs/${encodeURIComponent(report.run_id)}/report/json`;

    if (report.ai_notice) {
      els.aiNoticeBanner.textContent = report.ai_notice;
      els.aiNoticeBanner.hidden = false;
    } else {
      els.aiNoticeBanner.hidden = true;
    }

    if (report.error_message) {
      els.runErrorBanner.textContent = `Run error: ${report.error_message}`;
      els.runErrorBanner.hidden = false;
    } else {
      els.runErrorBanner.hidden = true;
    }

    els.resScore.textContent = `${report.health_score.score}`;
    els.resGrade.textContent = `Grade ${report.health_score.grade}`;
    els.resFormula.textContent = report.health_score.formula;
    const cf = report.candidates_found ?? 0;
    const cv = report.candidates_verified ?? 0;
    const cr = report.candidates_rejected ?? 0;
    els.resVerifyNote.textContent = `Several failed checks can belong to one issue. Verification: ${cf} candidates tested, ${cv} verified, ${cr} rejected as unverified.`;

    els.totTotal.textContent = String(report.totals.total);
    els.totPassed.textContent = String(report.totals.passed);
    els.totFailed.textContent = String(report.totals.failed);
    els.totSkipped.textContent = String(report.totals.skipped);

    const maxSev = Math.max(1, ...Object.values(report.severity_counts));
    els.severityChart.innerHTML = ["Critical", "High", "Medium", "Low"]
      .map((sev) => {
        const count = report.severity_counts[sev] || 0;
        const pct = Math.round((count / maxSev) * 100);
        return `
          <div class="sev-bar-row">
            <span>${sev}</span>
            <div class="sev-track"><div class="sev-fill fill-${sev}" style="width: ${pct}%"></div></div>
            <span>${count}</span>
          </div>
        `;
      })
      .join("");

    renderFilteredIssues();
    renderPageComparison(report);
    renderPagesTable(report);
  }

  function renderFilteredIssues() {
    if (!currentReport) return;
    const sevF = els.filterSeverity.value;
    const catF = els.filterCategory.value;
    const q = els.filterSearch.value.trim().toLowerCase();

    const matches = (iss) => {
      if (sevF !== "ALL" && iss.severity !== sevF) return false;
      if (catF !== "ALL" && iss.category !== catF) return false;
      if (q) {
        const hay = `${iss.title} ${iss.what_is_wrong} ${iss.where_on_page} ${iss.page_url} ${iss.observed_value}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    };

    const allIssues = currentReport.issues || [];
    const mainIssues = allIssues.filter((i) => i.bucket !== "minor" && matches(i));
    const minorIssues = allIssues.filter((i) => i.bucket === "minor" && matches(i));

    els.issuesCount.textContent = String(mainIssues.length);
    els.issuesList.innerHTML = mainIssues.length
      ? mainIssues.map((iss) => renderIssueCard(iss, currentReport.run_id)).join("")
      : `<p class="muted">No major issues match the current filters.</p>`;

    els.minorCount.textContent = String(minorIssues.length);
    if (minorIssues.length) {
      els.minorSection.hidden = false;
      els.minorList.innerHTML = minorIssues.map((iss) => renderIssueCard(iss, currentReport.run_id)).join("");
    } else {
      els.minorSection.hidden = true;
      els.minorList.innerHTML = "";
    }

    document.querySelectorAll("#results-section .evidence-btn").forEach((btn) => {
      btn.addEventListener("click", () => openLightbox(btn.dataset.src, btn.dataset.title));
    });
  }

  function renderPageComparison(report) {
    const pages = report.pages || [];
    if (!pages.length) {
      els.comparePageSelect.innerHTML = "";
      els.viewportCompare.innerHTML = `<p class="muted">No screenshots captured.</p>`;
      return;
    }
    els.comparePageSelect.innerHTML = pages
      .map((p, i) => `<option value="${i}">${escapeHtml(p.url)}</option>`)
      .join("");

    const showPage = (idx) => {
      const p = pages[idx];
      const vps = [
        ["1440x900", "Desktop (1440 px wide)"],
        ["768x1024", "Tablet (768 px wide)"],
        ["375x812", "Phone (375 px wide)"],
      ];
      els.viewportCompare.innerHTML = vps
        .map(([key, label]) => {
          const rel = p.screenshots ? p.screenshots[key] : "";
          const src = rel ? `/api/runs/${encodeURIComponent(report.run_id)}/files/${rel}` : "";
          return `
            <div class="compare-card">
              <div style="font-weight: 600; font-size: 0.85rem; margin-bottom: 6px;">${label}</div>
              ${
                src
                  ? `<img src="${escapeHtml(src)}" alt="${escapeHtml(p.url)} on ${label}" data-src="${escapeHtml(src)}" data-title="${escapeHtml(p.url)} — ${label}">`
                  : `<div class="empty-preview">Not captured</div>`
              }
            </div>
          `;
        })
        .join("");

      els.viewportCompare.querySelectorAll("img").forEach((img) => {
        img.addEventListener("click", () => openLightbox(img.dataset.src, img.dataset.title));
      });
    };

    showPage(0);
    els.comparePageSelect.onchange = () => showPage(parseInt(els.comparePageSelect.value, 10) || 0);
  }

  function renderPagesTable(report) {
    els.pagesTbody.innerHTML = (report.pages || [])
      .map(
        (p) => `
        <tr>
          <td><strong>${escapeHtml(p.url)}</strong><div class="muted small">${escapeHtml(p.title || "Untitled")}</div></td>
          <td>${escapeHtml(p.status_code ?? (p.load_error ? "Error" : "—"))}</td>
          <td>${p.links.length}</td>
          <td>${p.buttons.length}</td>
          <td>${p.forms.length}</td>
          <td>${p.images.length}</td>
          <td>${p.console_errors.length} / ${p.network_errors.length}</td>
        </tr>
      `
      )
      .join("");
  }

  els.runForm.addEventListener("submit", (e) => {
    e.preventDefault();
    startRun();
  });
  els.demoBtn.addEventListener("click", () => {
    els.targetUrl.value = demoUrl;
    startRun(demoUrl);
  });
  els.filterSeverity.addEventListener("change", renderFilteredIssues);
  els.filterCategory.addEventListener("change", renderFilteredIssues);
  els.filterSearch.addEventListener("input", renderFilteredIssues);
  els.refreshRunsBtn.addEventListener("click", () => loadRecentRuns({ manual: true }));

  loadHealth();
  const initialRunId = new URLSearchParams(window.location.search).get("run");
  if (initialRunId) {
    fetchAndRenderRun(initialRunId, { scroll: false });
  }
  loadRecentRuns();
})();
