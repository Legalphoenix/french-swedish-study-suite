import {
  LANGUAGE_META,
  buildLanguageHref,
  buildModuleHref,
  escapeHtml,
  fetchLanguageData,
  formatDueCount,
  formatPercent,
  loadDashboard,
} from "./shared.js";

const app = document.getElementById("app");
const language = document.body.dataset.language;

function formatLevelTitle(levelStatus) {
  const levelOrder = levelStatus?.currentLevelOrder || 1;
  const title = levelStatus?.currentLevelTitle || `Level ${levelOrder}`;
  const normalizedPrefix = `level ${levelOrder}`;
  if (title.toLowerCase().startsWith(normalizedPrefix)) {
    return title;
  }
  return `Level ${levelOrder}: ${title}`;
}

function pickContinueModule(languageData, dashboard) {
  const ranked = [...(dashboard.modules || [])].sort((left, right) => {
    const leftScore =
      (left.summary?.dueItems || 0) * 5 +
      (left.summary?.newItems || 0) * 2 +
      (100 - (left.summary?.mastery || 0));
    const rightScore =
      (right.summary?.dueItems || 0) * 5 +
      (right.summary?.newItems || 0) * 2 +
      (100 - (right.summary?.mastery || 0));
    return rightScore - leftScore;
  });
  const target = ranked[0];
  if (!target) {
    return languageData.modules[0] || null;
  }
  return languageData.modules.find((module) => module.slug === target.slug) || languageData.modules[0] || null;
}

function renderModuleRow(module, dashboardEntry) {
  const summary = dashboardEntry?.summary || {
    mastery: 0,
    dueItems: 0,
    newItems: module.items.length,
  };
  const levelStatus = dashboardEntry?.levelStatus || {
    currentLevelTitle: module.levels?.[0]?.title || "Level 1",
    currentLevelOrder: 1,
  };

  return `
    <a class="module-row" href="${buildModuleHref(language, module.slug)}">
      <div class="module-row-copy">
        <div class="module-row-topline">
          <span class="module-family">${escapeHtml(module.groupLabel)}</span>
          <span class="module-row-level">${escapeHtml(formatLevelTitle(levelStatus))}</span>
        </div>
        <h3 class="module-row-title">${escapeHtml(module.title)}</h3>
        <p class="module-row-purpose">${escapeHtml(module.purpose)}</p>
      </div>
      <div class="module-row-metrics">
        <span class="module-row-chip">${summary.dueItems ? `${summary.dueItems} due` : `${summary.newItems} new`}</span>
        <strong>${formatPercent(summary.mastery || 0)}</strong>
      </div>
    </a>
  `;
}

function renderGroup(languageData, dashboard, group) {
  const modules = languageData.modules.filter((module) => module.group === group.id);
  return `
    <section class="list-group">
      <div class="list-group-header">
        <p class="panel-kicker">${escapeHtml(group.label)}</p>
        <h2 class="section-title">${escapeHtml(group.title)}</h2>
        <p class="section-copy">${escapeHtml(group.summary)}</p>
      </div>
      <div class="module-row-list">
        ${modules
          .map((module) => renderModuleRow(module, dashboard.modules.find((entry) => entry.slug === module.slug)))
          .join("")}
      </div>
    </section>
  `;
}

function render(languageData, dashboard) {
  const meta = LANGUAGE_META[language];
  const continueModule = pickContinueModule(languageData, dashboard);
  const continueEntry = dashboard.modules.find((entry) => entry.slug === continueModule?.slug);

  app.innerHTML = `
    <div class="app-root landing-shell">
      <header class="suite-topbar">
        <div class="suite-mark">
          <p class="suite-eyebrow">${escapeHtml(meta.label)} Study Suite</p>
          <h1 class="suite-title">Private study system for serious daily work</h1>
          <p class="suite-copy">${escapeHtml(meta.accentCopy)}</p>
        </div>
        <nav class="language-switch" aria-label="Language switch">
          ${Object.keys(LANGUAGE_META)
            .map(
              (key) => `
                <a class="language-pill ${key === language ? "is-current" : ""}" href="${buildLanguageHref(key)}">
                  ${escapeHtml(LANGUAGE_META[key].label)}
                </a>
              `
            )
            .join("")}
        </nav>
        <a class="topbar-link" href="/index">Launcher</a>
      </header>

      <section class="landing-hero-grid">
        <section class="hero-surface hero-surface--primary">
          <p class="suite-eyebrow">${escapeHtml(languageData.tagline)}</p>
          <h2 class="landing-title">${escapeHtml(languageData.title)}</h2>
          <p class="landing-copy">${escapeHtml(languageData.overview)}</p>
          <p class="section-copy">${escapeHtml(languageData.dailyFocus)}</p>
        </section>

        <aside class="hero-surface hero-surface--aside">
          <p class="panel-kicker">Continue</p>
          <h2 class="panel-title">${escapeHtml(continueModule?.title || "Start here")}</h2>
          <p class="section-copy">${escapeHtml(continueModule?.purpose || languageData.dailyFocus)}</p>
          <div class="surface-stack compact-stack">
            <div class="surface-row">
              <span class="summary-label">Current level</span>
              <span class="summary-copy">${escapeHtml(
                formatLevelTitle(
                  continueEntry?.levelStatus || {
                    currentLevelTitle: continueModule?.levels?.[0]?.title || "Level 1",
                    currentLevelOrder: continueEntry?.levelStatus?.currentLevelOrder || 1,
                  }
                )
              )}</span>
            </div>
            <div class="surface-row">
              <span class="summary-label">Why now</span>
              <span class="summary-copy">${formatDueCount(continueEntry?.summary?.dueItems || 0)}</span>
            </div>
            <div class="surface-row">
              <span class="summary-label">Mastery</span>
              <span class="summary-copy">${formatPercent(continueEntry?.summary?.mastery || 0)}</span>
            </div>
          </div>
          ${
            continueModule
              ? `<a class="cta-button" href="${buildModuleHref(language, continueModule.slug)}">Open module</a>`
              : ""
          }
        </aside>
      </section>

      <section class="plain-module-list">
        ${languageData.groups.map((group) => renderGroup(languageData, dashboard, group)).join("")}
      </section>

      <details class="how-it-works">
        <summary>How it works</summary>
        <div class="surface-stack">
          ${languageData.method
            .map(
              (step, index) => `
                <div class="surface-row">
                  <span class="summary-label">Rule ${index + 1}</span>
                  <span class="summary-copy">${escapeHtml(step)}</span>
                </div>
              `
            )
            .join("")}
        </div>
      </details>
    </div>
  `;
}

async function init() {
  app.innerHTML = `
    <div class="app-root">
      <div class="surface">
        <p class="panel-kicker">Loading</p>
        <h1 class="panel-title">Preparing the study home</h1>
      </div>
    </div>
  `;

  try {
    const languageData = await fetchLanguageData(language);
    const dashboard = await loadDashboard(language, languageData);
    document.title = `${languageData.title} • Serious Study Suite`;
    render(languageData, dashboard);
  } catch (error) {
    app.innerHTML = `
      <div class="app-root">
        <div class="surface">
          <p class="panel-kicker">Load failed</p>
          <h1 class="panel-title">The study home could not be prepared.</h1>
          <p class="section-copy">${escapeHtml(error.message || "Unknown error")}</p>
        </div>
      </div>
    `;
  }
}

init();
