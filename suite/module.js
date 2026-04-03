import {
  LANGUAGE_META,
  buildLanguageHref,
  buildModuleHref,
  escapeHtml,
  fetchLanguageData,
  fetchNextCard,
  formatLatency,
  formatPercent,
  getAnswerText,
  getModule,
  getSessionId,
  loadDashboard,
  loadModuleProgress,
  mergeModuleIntoDashboard,
  normalizeAnswer,
  outcomeTitle,
  outcomeTone,
  postAttempt,
  queueReasonLabel,
  resetModule,
  speakText,
} from "./shared.js";

const app = document.getElementById("app");
const language = document.body.dataset.language;
const moduleSlug = document.body.dataset.module;

const state = {
  ready: false,
  phase: "answering",
  loadingCard: false,
  saving: false,
  languageData: null,
  module: null,
  dashboard: null,
  progress: null,
  currentCard: null,
  currentBuild: [],
  evaluation: null,
  cardStartedAt: 0,
  audioMessage: "",
  queueReason: "",
  saveError: "",
  sessionId: "",
};

function formatLevelTitle(levelStatus) {
  const levelOrder = levelStatus?.currentLevelOrder || 1;
  const title = levelStatus?.currentLevelTitle || `Level ${levelOrder}`;
  const normalizedPrefix = `level ${levelOrder}`;
  if (title.toLowerCase().startsWith(normalizedPrefix)) {
    return title;
  }
  return `Level ${levelOrder}: ${title}`;
}

function getCurrentStats() {
  if (!state.currentCard) {
    return null;
  }
  return state.progress.items[state.currentCard.id] || null;
}

function currentLatencyMs() {
  return Math.max(0, Math.round(performance.now() - state.cardStartedAt));
}

function buildBank(item) {
  const bank = [...(item.bank || [])];
  return bank.map((token, index) => {
    const usedCount = state.currentBuild.filter((candidate) => candidate === token).length;
    const availableCount = bank.filter((candidate, candidateIndex) => candidate === token && candidateIndex <= index).length;
    const used = usedCount >= availableCount;
    return `
      <button class="token-button ${used ? "is-used" : ""}" type="button" data-action="token" data-index="${index}">
        ${escapeHtml(token)}
      </button>
    `;
  });
}

function renderInteraction(item) {
  if (item.type === "build") {
    const answerPreview = state.currentBuild.length
      ? state.currentBuild.map((token) => `<span class="answer-chip">${escapeHtml(token)}</span>`).join("")
      : `<span class="summary-copy">Build the answer from the token bank.</span>`;
    const canSubmit = state.currentBuild.length >= (Array.isArray(item.answer) ? item.answer.length : 1);
    return `
      <div class="build-zone">
        <div class="answer-preview">${answerPreview}</div>
        <div class="token-bank">${buildBank(item).join("")}</div>
        <div class="build-actions">
          <button class="ghost-button" type="button" data-action="undo-build">Undo</button>
          <button class="ghost-button" type="button" data-action="reset-build">Clear</button>
          <button class="submit-button" type="button" data-action="submit-build" ${canSubmit ? "" : "disabled"}>Check answer</button>
        </div>
      </div>
    `;
  }

  return `
    <div class="prompt-option-grid">
      ${(item.options || [])
        .map((option) => {
          const optionState = state.phase === "reviewed"
            ? normalizeAnswer(option) === normalizeAnswer(getAnswerText(item))
              ? "is-correct"
              : normalizeAnswer(option) === normalizeAnswer(state.evaluation?.answerValue)
                ? "is-wrong"
                : ""
            : "";
          return `
            <button class="prompt-option ${optionState}" type="button" data-action="choice" data-value="${escapeHtml(option)}">
              <span class="option-title">${escapeHtml(option)}</span>
            </button>
          `;
        })
        .join("")}
    </div>
  `;
}

function renderModuleStrip() {
  return `
    <nav class="module-strip" aria-label="Module strip">
      ${state.languageData.modules
        .map((module) => {
          const entry = state.dashboard.modules.find((candidate) => candidate.slug === module.slug);
          const currentLevel = entry?.levelStatus?.currentLevelOrder || 1;
          return `
            <a class="module-strip-link ${module.slug === state.module.slug ? "is-current" : ""}" href="${buildModuleHref(language, module.slug)}">
              <span>${escapeHtml(module.shortTitle || module.title)}</span>
              <small>${entry?.summary?.dueItems ? `${entry.summary.dueItems} due` : `L${currentLevel}`}</small>
            </a>
          `;
        })
        .join("")}
    </nav>
  `;
}

function renderHeaderStrip() {
  const summary = state.progress.summary;
  const levelStatus = state.progress.levelStatus;
  return `
    <section class="module-header-strip">
      <div class="module-header-copy">
        <div class="module-chip-row">
          <span class="module-pill">${escapeHtml(state.module.groupLabel)}</span>
          <span class="status-pill">${escapeHtml(formatLevelTitle(levelStatus))}</span>
          <span class="signal-pill">${queueReasonLabel(state.queueReason)}</span>
        </div>
        <h2 class="module-title">${escapeHtml(state.module.title)}</h2>
        <p class="module-copy">${escapeHtml(state.module.purpose)}</p>
      </div>
      <div class="header-metrics">
        <div>
          <span class="small-label">Due</span>
          <strong>${summary.dueItems}</strong>
        </div>
        <div>
          <span class="small-label">Mastery</span>
          <strong>${formatPercent(summary.mastery)}</strong>
        </div>
        <div>
          <span class="small-label">Stable</span>
          <strong>${summary.stableItems}</strong>
        </div>
      </div>
    </section>
  `;
}

function renderLevelLadder() {
  return `
    <div class="level-ladder">
      ${state.progress.levelStatus.levels
        .map(
          (level) => `
            <div class="level-row ${level.isCurrent ? "is-current" : ""} ${level.completed ? "is-complete" : ""}">
              <div>
                <strong>${escapeHtml(level.title)}</strong>
                <div class="summary-copy">${escapeHtml(level.summary || level.exitCriteria)}</div>
              </div>
              <div class="level-row-meta">
                <span>${level.summaryStats?.seenItems || 0}/${level.summaryStats?.totalItems || 0}</span>
                <span>${formatPercent(level.summaryStats?.mastery || 0)}</span>
              </div>
            </div>
          `
        )
        .join("")}
    </div>
  `;
}

function renderProgressRail() {
  const rollups = (state.progress.subskillRollups || []).slice(0, 6);
  return `
    <details class="context-rail">
      <summary>Progress</summary>
      <div class="context-surface">
        <div class="surface-row">
          <span class="summary-label">Current level</span>
          <span class="summary-copy">${escapeHtml(formatLevelTitle(state.progress.levelStatus))}</span>
        </div>
        <div class="surface-row">
          <span class="summary-label">Watch for this</span>
          <span class="summary-copy">${escapeHtml(state.module.watchFor)}</span>
        </div>
        ${renderLevelLadder()}
        <div class="compact-list">
          ${rollups
            .map(
              (rollup) => `
                <div class="compact-row">
                  <div>
                    <strong>${escapeHtml(rollup.label)}</strong>
                    <div class="summary-copy">${rollup.attemptedItems}/${rollup.totalItems} seen</div>
                  </div>
                  <span>${formatPercent(rollup.mastery)}</span>
                </div>
              `
            )
            .join("")}
        </div>
        <button class="ghost-button" type="button" data-action="reset-module">Reset module</button>
      </div>
    </details>
  `;
}

function renderResolutionRail() {
  const answerText = state.currentCard ? getAnswerText(state.currentCard) : "";
  return `
    <details class="context-rail" open>
      <summary>Resolution</summary>
      <div class="context-surface">
        <h3 class="feedback-title">${escapeHtml(outcomeTitle(state.evaluation))}</h3>
        <div class="feedback-list">
          <div class="feedback-row">
            <div class="small-label">Exact cue</div>
            <div class="feedback-copy">${escapeHtml(state.currentCard.cue)}</div>
          </div>
          <div class="feedback-row">
            <div class="small-label">Common trap</div>
            <div class="feedback-copy">${escapeHtml(state.currentCard.trap)}</div>
          </div>
          <div class="feedback-row">
            <div class="small-label">Correct answer</div>
            <div class="feedback-copy">${escapeHtml(answerText)}</div>
          </div>
          ${
            state.saveError
              ? `<div class="feedback-row"><div class="small-label">Sync</div><div class="feedback-copy">${escapeHtml(
                  state.saveError
                )}</div></div>`
              : ""
          }
        </div>
        <div class="prompt-actions">
          <button class="next-button" type="button" data-action="next-card">Next item</button>
          <button class="ghost-button" type="button" data-action="reset-module">Reset module</button>
        </div>
      </div>
    </details>
  `;
}

function renderPromptSurface() {
  if (!state.currentCard) {
    return `
      <section class="drill-surface">
        <p class="panel-kicker">Complete</p>
        <h2 class="panel-title">This module has no more items to schedule right now.</h2>
        <p class="section-copy">Reset the module for a clean restart or return later when weak items are due again.</p>
      </section>
    `;
  }

  const stats = getCurrentStats();
  const dueCopy = stats?.attempts
    ? stats.dueAt > 0 && stats.dueAt <= Date.now()
      ? "Due now"
      : "Returning later"
    : "New item";
  const audioButton = state.currentCard.audioText
    ? `<button class="surface-button audio-button" type="button" data-action="play-audio">${escapeHtml(
        state.currentCard.audioButtonLabel || "Play audio"
      )}</button>`
    : "";

  return `
    <section class="drill-surface">
      <div class="drill-head">
        <div>
          <p class="panel-kicker">Active drill</p>
          <h2 class="panel-title">${escapeHtml(state.currentCard.modeLabel || state.module.modeLabel || "Focused retrieval")}</h2>
        </div>
        <div class="drill-head-meta">
          <span class="status-pill">${escapeHtml(dueCopy)}</span>
          <span class="speed-pill">${formatLatency(state.evaluation?.latencyMs || stats?.avgLatencyMs || 0)}</span>
        </div>
      </div>
      <div class="prompt-box">
        <p class="small-label">${escapeHtml(state.currentCard.promptLabel)}</p>
        <h3 class="prompt-headline">${escapeHtml(state.currentCard.promptText)}</h3>
        ${state.currentCard.translation ? `<p class="prompt-copy">${escapeHtml(state.currentCard.translation)}</p>` : ""}
        ${state.currentCard.promptNote ? `<p class="prompt-copy">${escapeHtml(state.currentCard.promptNote)}</p>` : ""}
      </div>
      <div class="prompt-toolbar">
        <span class="module-row-level">${queueReasonLabel(state.queueReason)}</span>
        ${audioButton}
      </div>
      ${state.audioMessage ? `<p class="footer-note">${escapeHtml(state.audioMessage)}</p>` : ""}
      ${renderInteraction(state.currentCard)}
    </section>
  `;
}

function render() {
  if (!state.ready) {
    app.innerHTML = `
      <div class="app-root">
        <div class="surface">
          <p class="panel-kicker">Loading</p>
          <h1 class="panel-title">Preparing the drill workspace</h1>
        </div>
      </div>
    `;
    return;
  }

  const meta = LANGUAGE_META[language];
  app.innerHTML = `
    <div class="app-root module-shell">
      <header class="suite-topbar">
        <div class="suite-mark">
          <p class="suite-eyebrow">${escapeHtml(meta.label)} Study Suite</p>
          <h1 class="suite-title">Serious study, one bottleneck at a time</h1>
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

      ${renderModuleStrip()}
      ${renderHeaderStrip()}

      <section class="focus-layout">
        <div class="focus-main">
          ${renderPromptSurface()}
          ${
            state.phase === "reviewed"
              ? `<div class="inline-result is-${outcomeTone(state.evaluation)}">
                  <strong>${escapeHtml(outcomeTitle(state.evaluation))}</strong>
                  <span>${escapeHtml(state.currentCard.cue)}</span>
                </div>`
              : ""
          }
        </div>
        <aside class="focus-aside">${state.phase === "reviewed" ? renderResolutionRail() : renderProgressRail()}</aside>
      </section>
    </div>
  `;
}

async function loadNext() {
  state.loadingCard = true;
  state.saveError = "";
  render();
  try {
    const response = await fetchNextCard(language, state.module.slug, state.sessionId);
    state.currentCard = response.card || null;
    state.queueReason = response.queueReason || "maintenance-challenge";
    state.progress.summary = response.summary;
    state.progress.levelStatus = response.levelStatus;
    state.progress.subskillRollups = response.subskillRollups || [];
    state.progress.dueCounts = response.dueCounts || state.progress.dueCounts;
    mergeModuleIntoDashboard(state.dashboard, state.module.slug, response);
    state.currentBuild = [];
    state.evaluation = null;
    state.audioMessage = "";
    state.phase = "answering";
    state.cardStartedAt = performance.now();
  } catch (error) {
    state.saveError = "The next item could not be loaded.";
  } finally {
    state.loadingCard = false;
    render();
  }
}

async function handleAudio() {
  if (!state.currentCard?.audioText) {
    return;
  }
  const success = await speakText(state.currentCard.audioText, language, {
    rate: state.currentCard.audioRate || 0.92,
  });
  state.audioMessage = success ? "" : "No matching voice is available in this browser.";
  render();
}

async function saveAttempt(result) {
  state.saving = true;
  render();
  try {
    const response = await postAttempt({
      language,
      module: state.module.slug,
      sessionId: state.sessionId,
      itemId: state.currentCard.id,
      correct: result.correct,
      slow: result.slow,
      latencyMs: result.latencyMs,
      answer: result.answerValue,
      errorTag: result.correct ? "" : state.currentCard.errorTag || "contrast-miss",
    });
    state.progress.items[state.currentCard.id] = response.itemProgress;
    state.progress.summary = response.summary;
    state.progress.history = response.history || [];
    state.progress.levelStatus = response.levelStatus;
    state.progress.subskillRollups = response.subskillRollups || [];
    state.progress.dueCounts = response.dueCounts || state.progress.dueCounts;
    mergeModuleIntoDashboard(state.dashboard, state.module.slug, response);
  } catch (error) {
    state.saveError = "The attempt was scored locally, but the server did not confirm it.";
  } finally {
    state.saving = false;
    render();
  }
}

async function finalizeAttempt(answerValue, correct) {
  const result = {
    correct,
    slow: correct && currentLatencyMs() > (state.currentCard.speedTargetMs || state.module.speedTargetMs || 4200),
    latencyMs: currentLatencyMs(),
    answerValue,
  };
  state.evaluation = result;
  state.phase = "reviewed";
  render();
  await saveAttempt(result);
}

function handleChoice(value) {
  if (state.phase === "reviewed" || state.saving || !state.currentCard) {
    return;
  }
  const correct = normalizeAnswer(value) === normalizeAnswer(getAnswerText(state.currentCard));
  finalizeAttempt(value, correct);
}

function handleToken(index) {
  if (state.phase === "reviewed" || state.saving || !state.currentCard) {
    return;
  }
  const token = state.currentCard.bank[index];
  state.currentBuild = [...state.currentBuild, token];
  render();
}

function handleUndoBuild() {
  if (state.phase === "reviewed" || state.saving) {
    return;
  }
  state.currentBuild = state.currentBuild.slice(0, -1);
  render();
}

function handleResetBuild() {
  if (state.phase === "reviewed" || state.saving) {
    return;
  }
  state.currentBuild = [];
  render();
}

function handleSubmitBuild() {
  if (state.phase === "reviewed" || state.saving || !state.currentCard) {
    return;
  }
  const answerValue = state.currentBuild.join(state.currentCard.joiner ?? " ");
  const correct = normalizeAnswer(answerValue) === normalizeAnswer(getAnswerText(state.currentCard));
  finalizeAttempt(answerValue, correct);
}

async function handleResetModule() {
  if (!window.confirm(`Reset all saved progress for ${state.module.title}?`)) {
    return;
  }
  state.saving = true;
  render();
  try {
    const response = await resetModule(language, state.module.slug);
    state.progress = {
      summary: response.summary,
      items: response.items || {},
      history: response.history || [],
      levelStatus: response.levelStatus,
      subskillRollups: response.subskillRollups || [],
      dueCounts: response.dueCounts || response.summary,
    };
    mergeModuleIntoDashboard(state.dashboard, state.module.slug, response);
    await loadNext();
  } catch (error) {
    state.saveError = "Reset failed. The saved module state was not changed.";
    state.saving = false;
    render();
  }
}

app.addEventListener("click", (event) => {
  const target = event.target.closest("[data-action]");
  if (!target) {
    return;
  }

  const { action } = target.dataset;
  if (action === "choice") {
    handleChoice(target.dataset.value);
    return;
  }
  if (action === "token") {
    handleToken(Number(target.dataset.index));
    return;
  }
  if (action === "undo-build") {
    handleUndoBuild();
    return;
  }
  if (action === "reset-build") {
    handleResetBuild();
    return;
  }
  if (action === "submit-build") {
    handleSubmitBuild();
    return;
  }
  if (action === "next-card") {
    loadNext();
    return;
  }
  if (action === "play-audio") {
    handleAudio();
    return;
  }
  if (action === "reset-module") {
    handleResetModule();
  }
});

async function init() {
  render();

  try {
    const languageData = await fetchLanguageData(language);
    const module = getModule(languageData, moduleSlug);
    if (!module) {
      throw new Error(`Unknown module: ${moduleSlug}`);
    }

    const [dashboard, progress] = await Promise.all([
      loadDashboard(language, languageData),
      loadModuleProgress(language, module),
    ]);

    state.languageData = languageData;
    state.module = module;
    state.dashboard = dashboard;
    state.progress = progress;
    state.sessionId = getSessionId(language, module.slug);
    state.ready = true;
    document.title = `${module.title} • ${LANGUAGE_META[language].label} Study Suite`;
    render();
    await loadNext();
  } catch (error) {
    app.innerHTML = `
      <div class="app-root">
        <div class="surface">
          <p class="panel-kicker">Load failed</p>
          <h1 class="panel-title">The study workspace could not be prepared.</h1>
          <p class="section-copy">${escapeHtml(error.message || "Unknown error")}</p>
        </div>
      </div>
    `;
  }
}

init();
