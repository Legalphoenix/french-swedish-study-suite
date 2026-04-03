const CACHE_PREFIX = "serious-study-suite";
const API_BASE = "/api";
const dataCache = new Map();

export const LANGUAGE_META = {
  french: {
    label: "French",
    shortLabel: "FR",
    partner: "swedish",
    landingHref: "/french/",
    accentCopy: "sound, structure, and phrase control",
  },
  swedish: {
    label: "Swedish",
    shortLabel: "SV",
    partner: "french",
    landingHref: "/swedish/",
    accentCopy: "forms, word order, and spoken clarity",
  },
};

export function clamp(value, minimum, maximum) {
  return Math.min(maximum, Math.max(minimum, value));
}

export function formatPercent(value) {
  return `${Math.round(value || 0)}%`;
}

export function formatLatency(ms) {
  if (!Number.isFinite(ms) || ms <= 0) {
    return "0.0s";
  }
  return `${(ms / 1000).toFixed(1)}s`;
}

export function formatAttempts(value) {
  return `${value} rep${value === 1 ? "" : "s"}`;
}

export function formatDueCount(value) {
  if (!value) {
    return "Nothing due";
  }
  return `${value} ${value === 1 ? "item" : "items"} due`;
}

export function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

export function buildLanguageHref(language) {
  return LANGUAGE_META[language]?.landingHref || "/";
}

export function buildModuleHref(language, moduleSlug) {
  return `/${language}/${moduleSlug}/`;
}

export function getPartnerLanguage(language) {
  return LANGUAGE_META[language]?.partner || "french";
}

function cacheKey(kind, language, moduleSlug = "") {
  return [CACHE_PREFIX, kind, language, moduleSlug].filter(Boolean).join(":");
}

function writeCache(key, payload) {
  try {
    window.localStorage.setItem(
      key,
      JSON.stringify({
        cachedAt: Date.now(),
        payload,
      })
    );
  } catch (error) {
    return;
  }
}

function readCache(key) {
  try {
    const raw = window.localStorage.getItem(key);
    if (!raw) {
      return null;
    }
    const parsed = JSON.parse(raw);
    return parsed?.payload ?? null;
  } catch (error) {
    return null;
  }
}

async function fetchJson(url, options = null) {
  const response = await window.fetch(url, {
    cache: "no-store",
    credentials: "same-origin",
    headers: {
      Accept: "application/json",
      ...(options?.body ? { "Content-Type": "application/json" } : {}),
      ...(options?.headers || {}),
    },
    ...(options || {}),
  });

  if (!response.ok) {
    throw new Error(`Request failed with status ${response.status}`);
  }

  return response.json();
}

export async function fetchLanguageData(language) {
  if (dataCache.has(language)) {
    return dataCache.get(language);
  }

  const request = fetchJson(`/suite/data/${language}.json`);
  dataCache.set(language, request);
  return request;
}

export function getModule(languageData, moduleSlug) {
  return languageData.modules.find((module) => module.slug === moduleSlug) || null;
}

export function createEmptyItemProgress() {
  return {
    attempts: 0,
    correctAttempts: 0,
    wrongAttempts: 0,
    slowCorrectAttempts: 0,
    currentStreak: 0,
    bestStreak: 0,
    avgLatencyMs: 0,
    bestLatencyMs: 0,
    lastSeenAt: 0,
    lastCorrectAt: 0,
    dueAt: 0,
    stabilityScore: 0,
    lapseCount: 0,
    recentError: "",
    recentAnswer: "",
    createdAt: 0,
    updatedAt: 0,
  };
}

export function buildDefaultSummary(module) {
  return {
    language: module.language,
    module: module.slug,
    totalItems: module.items.length,
    seenItems: 0,
    stableItems: 0,
    newItems: module.items.length,
    dueItems: 0,
    attempts: 0,
    accuracy: 0,
    avgLatencyMs: 0,
    mastery: 0,
    recentAccuracy: 0,
  };
}

export function buildDefaultLevelStatus(module) {
  const levels = (module.levels || []).map((level, index) => ({
    id: level.id,
    order: level.order || index + 1,
    title: level.title,
    summary: level.summary || "",
    targetItems: level.targetItems || 0,
    entryCriteria: level.entryCriteria || "",
    exitCriteria: level.exitCriteria || "",
    unlocked: index === 0,
    completed: false,
    isCurrent: index === 0,
    summaryStats: buildDefaultSummary({ ...module, items: module.items.filter((item) => item.levelId === level.id) }),
  }));

  return {
    currentLevelId: levels[0]?.id || "",
    currentLevelTitle: levels[0]?.title || "",
    currentLevelOrder: levels[0]?.order || 1,
    unlockedLevelIds: levels.length ? [levels[0].id] : [],
    unlockedCount: levels.length ? 1 : 0,
    completedLevels: 0,
    totalLevels: levels.length,
    completed: false,
    recentAccuracyWindow: 0,
    levels,
  };
}

export function buildDefaultDashboard(languageData) {
  return {
    language: languageData.language,
    dueNow: 0,
    stableItems: 0,
    attempts: 0,
    accuracy: 0,
    modules: languageData.modules.map((module) => ({
      slug: module.slug,
      title: module.title,
      shortTitle: module.shortTitle || module.title,
      summary: buildDefaultSummary(module),
      levelStatus: buildDefaultLevelStatus(module),
      dueCounts: {
        dueItems: 0,
        newItems: module.items.length,
        stableItems: 0,
      },
    })),
    weakModules: [],
  };
}

export function buildDefaultModuleProgress(language, module) {
  return {
    language,
    module: module.slug,
    summary: buildDefaultSummary(module),
    items: {},
    history: [],
    levelStatus: buildDefaultLevelStatus(module),
    subskillRollups: (module.subskills || []).map((subskill) => ({
      id: subskill.id,
      label: subskill.label,
      attemptedItems: 0,
      totalItems: module.items.filter((item) => item.subskillIds.includes(subskill.id)).length,
      dueItems: 0,
      stableItems: 0,
      mastery: 0,
      accuracy: 0,
    })),
    dueCounts: {
      dueItems: 0,
      newItems: module.items.length,
      stableItems: 0,
    },
  };
}

export async function loadDashboard(language, languageData) {
  const key = cacheKey("dashboard", language);
  try {
    const payload = await fetchJson(`${API_BASE}/dashboard?language=${encodeURIComponent(language)}`);
    writeCache(key, payload);
    return payload;
  } catch (error) {
    const cached = readCache(key);
    if (cached) {
      return cached;
    }
    return buildDefaultDashboard(languageData);
  }
}

export async function loadModuleProgress(language, module) {
  const key = cacheKey("module", language, module.slug);
  try {
    const payload = await fetchJson(
      `${API_BASE}/module-progress?language=${encodeURIComponent(language)}&module=${encodeURIComponent(module.slug)}`
    );
    writeCache(key, payload);
    return payload;
  } catch (error) {
    const cached = readCache(key);
    if (cached) {
      return cached;
    }
    return buildDefaultModuleProgress(language, module);
  }
}

export async function fetchNextCard(language, moduleSlug, sessionId) {
  return fetchJson(
    `${API_BASE}/next-card?language=${encodeURIComponent(language)}&module=${encodeURIComponent(moduleSlug)}&sessionId=${encodeURIComponent(
      sessionId
    )}`
  );
}

export async function postAttempt(payload) {
  return fetchJson(`${API_BASE}/attempt`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function resetModule(language, moduleSlug) {
  return fetchJson(`${API_BASE}/reset`, {
    method: "POST",
    body: JSON.stringify({
      language,
      module: moduleSlug,
    }),
  });
}

export function mergeModuleIntoDashboard(dashboard, moduleSlug, payload) {
  if (!dashboard?.modules) {
    return;
  }

  const target = dashboard.modules.find((module) => module.slug === moduleSlug);
  if (target) {
    if (payload.summary) {
      target.summary = payload.summary;
    }
    if (payload.levelStatus) {
      target.levelStatus = payload.levelStatus;
    }
    if (payload.dueCounts) {
      target.dueCounts = payload.dueCounts;
    }
  }

  dashboard.dueNow = dashboard.modules.reduce((total, module) => total + (module.summary?.dueItems || 0), 0);
  dashboard.stableItems = dashboard.modules.reduce((total, module) => total + (module.summary?.stableItems || 0), 0);
  dashboard.attempts = dashboard.modules.reduce((total, module) => total + (module.summary?.attempts || 0), 0);

  const totals = dashboard.modules.reduce(
    (combined, module) => {
      const attempts = module.summary?.attempts || 0;
      combined.weightedAccuracy += (module.summary?.accuracy || 0) * attempts;
      combined.attempts += attempts;
      return combined;
    },
    {
      weightedAccuracy: 0,
      attempts: 0,
    }
  );

  dashboard.accuracy = totals.attempts ? totals.weightedAccuracy / totals.attempts : 0;
}

export function getSessionId(language, moduleSlug) {
  const key = cacheKey("session", language, moduleSlug);
  try {
    const existing = window.sessionStorage.getItem(key);
    if (existing) {
      return existing;
    }
    const value = `${moduleSlug}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
    window.sessionStorage.setItem(key, value);
    return value;
  } catch (error) {
    return `${moduleSlug}-fallback-session`;
  }
}

export function normalizeAnswer(value) {
  return String(value || "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}

export function getAnswerText(item) {
  if (Array.isArray(item.answer)) {
    return item.answer.join(item.joiner ?? " ");
  }
  return item.answer;
}

let voicePromise = null;

function listVoices() {
  if (!("speechSynthesis" in window)) {
    return Promise.resolve([]);
  }

  if (voicePromise) {
    return voicePromise;
  }

  voicePromise = new Promise((resolve) => {
    const finish = () => resolve(window.speechSynthesis.getVoices());
    const voices = window.speechSynthesis.getVoices();
    if (voices.length) {
      resolve(voices);
      return;
    }

    const timeout = window.setTimeout(finish, 800);
    window.speechSynthesis.addEventListener(
      "voiceschanged",
      () => {
        window.clearTimeout(timeout);
        finish();
      },
      { once: true }
    );
  });

  return voicePromise;
}

export async function speakText(text, language, options = {}) {
  if (!text || !("speechSynthesis" in window)) {
    return false;
  }

  const voices = await listVoices();
  const utterance = new SpeechSynthesisUtterance(text);
  utterance.lang = language === "french" ? "fr-FR" : "sv-SE";
  utterance.rate = clamp(options.rate ?? 0.92, 0.75, 1.2);
  utterance.pitch = clamp(options.pitch ?? 1, 0.8, 1.2);

  const selectedVoice = voices.find((voice) => voice.lang.toLowerCase().startsWith(utterance.lang.slice(0, 2).toLowerCase()));
  if (selectedVoice) {
    utterance.voice = selectedVoice;
  }

  window.speechSynthesis.cancel();
  window.speechSynthesis.speak(utterance);
  return true;
}

export function outcomeTone(result) {
  if (!result) {
    return "neutral";
  }
  if (result.correct && !result.slow) {
    return "success";
  }
  if (result.correct && result.slow) {
    return "warning";
  }
  return "danger";
}

export function outcomeTitle(result) {
  if (!result) {
    return "Waiting for an answer";
  }
  if (result.correct && !result.slow) {
    return "Correct and stable";
  }
  if (result.correct && result.slow) {
    return "Correct, but not fast enough yet";
  }
  return "Missed the contrast";
}

export function queueReasonLabel(reason) {
  switch (reason) {
    case "queued-review":
      return "Returning after a miss";
    case "queued-slow-review":
      return "Returning after a slow hit";
    case "due-weak":
      return "Weak items resurfacing";
    case "new-current-level":
      return "New work from the current level";
    case "maintenance-challenge":
      return "Maintenance and challenge mix";
    default:
      return "Study queue";
  }
}
