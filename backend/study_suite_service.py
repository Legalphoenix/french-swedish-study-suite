#!/usr/bin/env python3
"""Shared persistence and static serving for the French and Swedish study suite."""

from __future__ import annotations

import argparse
import json
import logging
import random
import sqlite3
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

MAX_REQUEST_BYTES = 128 * 1024
MODULE_HISTORY_LIMIT = 12
RECENT_ATTEMPT_WINDOW = 20
DEFAULT_PROFILE_ID = "default"
DEFAULT_SESSION_ID = "default-session"
DAILY_NEW_CAP = 6
LOG = logging.getLogger("study_suite_service")


class ValidationError(ValueError):
    """Raised when a request cannot be safely stored."""


def current_time_ms() -> int:
    return int(time.time() * 1000)


def start_of_day_ms(timestamp_ms: int | None = None) -> int:
    timestamp = (timestamp_ms or current_time_ms()) / 1000
    local = time.localtime(timestamp)
    midnight = time.struct_time(
        (
            local.tm_year,
            local.tm_mon,
            local.tm_mday,
            0,
            0,
            0,
            local.tm_wday,
            local.tm_yday,
            local.tm_isdst,
        )
    )
    return int(time.mktime(midnight) * 1000)


def clamp(value: float, minimum: float, maximum: float) -> float:
    return min(maximum, max(minimum, value))


def number_or(value: Any, fallback: int | float) -> int | float:
    if isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)):
        return value
    return fallback


def normalize_text(value: Any) -> str:
    return str(value or "").strip()


def choose_weighted(candidates: list[tuple[Any, float]]) -> Any | None:
    if not candidates:
        return None
    total = sum(max(weight, 0) for _, weight in candidates)
    if total <= 0:
        return candidates[0][0]
    cursor = random.random() * total
    for candidate, weight in candidates:
        cursor -= max(weight, 0)
        if cursor <= 0:
            return candidate
    return candidates[-1][0]


def summary_template(language: str, module_slug: str, total_items: int) -> dict[str, Any]:
    return {
        "language": language,
        "module": module_slug,
        "totalItems": total_items,
        "seenItems": 0,
        "stableItems": 0,
        "newItems": total_items,
        "dueItems": 0,
        "attempts": 0,
        "accuracy": 0,
        "avgLatencyMs": 0,
        "mastery": 0,
        "recentAccuracy": 0,
    }


def default_item_progress() -> dict[str, Any]:
    return {
        "attempts": 0,
        "correctAttempts": 0,
        "wrongAttempts": 0,
        "slowCorrectAttempts": 0,
        "currentStreak": 0,
        "bestStreak": 0,
        "avgLatencyMs": 0,
        "bestLatencyMs": 0,
        "lastSeenAt": 0,
        "lastCorrectAt": 0,
        "dueAt": 0,
        "stabilityScore": 0,
        "lapseCount": 0,
        "recentError": "",
        "recentAnswer": "",
        "createdAt": 0,
        "updatedAt": 0,
    }


@dataclass(frozen=True)
class LevelInfo:
    id: str
    order: int
    title: str
    summary: str
    target_items: int
    entry_criteria: str
    exit_criteria: str


@dataclass(frozen=True)
class ModuleInfo:
    slug: str
    title: str
    short_title: str
    group_label: str
    total_items: int
    levels: tuple[LevelInfo, ...]
    payload: dict[str, Any]


class Curriculum:
    """Loads and validates the static curriculum data."""

    def __init__(self, content_root: str | Path):
        self.content_root = Path(content_root)
        self.languages: dict[str, dict[str, Any]] = {}
        self.modules: dict[tuple[str, str], ModuleInfo] = {}
        self.items: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.module_order: dict[str, list[ModuleInfo]] = {}
        self._load()

    def _normalize_module(self, module: dict[str, Any]) -> dict[str, Any]:
        levels = []
        raw_levels = module.get("levels") or []
        if raw_levels:
            for index, level in enumerate(raw_levels, start=1):
                levels.append(
                    {
                        "id": normalize_text(level.get("id") or f"l{index}"),
                        "order": int(level.get("order") or index),
                        "title": normalize_text(level.get("title") or f"Level {index}"),
                        "summary": normalize_text(level.get("summary") or ""),
                        "targetItems": int(level.get("targetItems") or level.get("itemCount") or 0),
                        "entryCriteria": normalize_text(level.get("entryCriteria") or ""),
                        "exitCriteria": normalize_text(level.get("exitCriteria") or ""),
                    }
                )
        else:
            levels = [
                {
                    "id": "l1",
                    "order": 1,
                    "title": "Level 1",
                    "summary": "Foundational items.",
                    "targetItems": len(module.get("items") or []),
                    "entryCriteria": "Open",
                    "exitCriteria": "80% of items attempted twice and stable.",
                }
            ]

        level_lookup = {level["id"]: level for level in levels}
        normalized_items = []
        for item in module.get("items") or []:
            level_id = normalize_text(item.get("levelId") or levels[0]["id"])
            if level_id not in level_lookup:
                raise ValidationError(f"Unknown levelId {level_id} in module {module.get('slug')}.")
            level = level_lookup[level_id]
            normalized = dict(item)
            normalized["levelId"] = level_id
            normalized["levelOrder"] = int(item.get("levelOrder") or level["order"])
            normalized["conceptId"] = normalize_text(item.get("conceptId") or item.get("id"))
            normalized["introducedAtLevel"] = normalize_text(item.get("introducedAtLevel") or level_id)
            raw_bank = item.get("bank")
            if isinstance(raw_bank, list):
                normalized["bank"] = list(raw_bank)
                normalized["studyBank"] = normalize_text(item.get("studyBank") or "main")
            else:
                if normalized.get("type") != "build":
                    normalized.pop("bank", None)
                normalized["studyBank"] = normalize_text(item.get("studyBank") or raw_bank or "main")
            normalized["tags"] = list(item.get("tags") or [])
            normalized_items.append(normalized)

        module["levels"] = levels
        module["items"] = normalized_items
        return module

    def _load(self) -> None:
        for language in ("french", "swedish"):
            path = self.content_root / f"{language}.json"
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["modules"] = [self._normalize_module(module) for module in payload["modules"]]
            self.languages[language] = payload
            self.module_order[language] = []
            for module in payload["modules"]:
                levels = tuple(
                    LevelInfo(
                        id=level["id"],
                        order=int(level["order"]),
                        title=level["title"],
                        summary=level["summary"],
                        target_items=int(level["targetItems"] or 0),
                        entry_criteria=level["entryCriteria"],
                        exit_criteria=level["exitCriteria"],
                    )
                    for level in sorted(module["levels"], key=lambda candidate: candidate["order"])
                )
                info = ModuleInfo(
                    slug=module["slug"],
                    title=module["title"],
                    short_title=module.get("shortTitle") or module["title"],
                    group_label=module.get("groupLabel") or "",
                    total_items=len(module["items"]),
                    levels=levels,
                    payload=module,
                )
                self.modules[(language, module["slug"])] = info
                self.module_order[language].append(info)
                for item in module["items"]:
                    self.items[(language, module["slug"], item["id"])] = item

    def validate_language(self, language: Any) -> str:
        candidate = normalize_text(language)
        if candidate not in self.languages:
            raise ValidationError("Unknown language.")
        return candidate

    def validate_module(self, language: str, module_slug: Any) -> ModuleInfo:
        candidate = normalize_text(module_slug)
        key = (language, candidate)
        if key not in self.modules:
            raise ValidationError("Unknown module.")
        return self.modules[key]

    def validate_item(self, language: str, module_slug: str, item_id: Any) -> str:
        candidate = normalize_text(item_id)
        if (language, module_slug, candidate) not in self.items:
            raise ValidationError("Unknown item.")
        return candidate

    def validate_session_id(self, session_id: Any) -> str:
        candidate = normalize_text(session_id) or DEFAULT_SESSION_ID
        if len(candidate) > 96:
            raise ValidationError("Session id is too long.")
        return candidate

    def get_item(self, language: str, module_slug: str, item_id: str) -> dict[str, Any]:
        return self.items[(language, module_slug, item_id)]

    def iter_modules(self, language: str) -> list[ModuleInfo]:
        return list(self.module_order.get(language, []))


class ProgressStore:
    """SQLite-backed progress store."""

    def __init__(self, db_path: str | Path, curriculum: Curriculum):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.curriculum = curriculum
        self._lock = threading.Lock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        return connection

    def _ensure_column(self, connection: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS item_progress (
                    profile_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    module_slug TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    correct_attempts INTEGER NOT NULL DEFAULT 0,
                    wrong_attempts INTEGER NOT NULL DEFAULT 0,
                    slow_correct_attempts INTEGER NOT NULL DEFAULT 0,
                    current_streak INTEGER NOT NULL DEFAULT 0,
                    best_streak INTEGER NOT NULL DEFAULT 0,
                    avg_latency_ms REAL NOT NULL DEFAULT 0,
                    best_latency_ms REAL NOT NULL DEFAULT 0,
                    last_seen_at INTEGER NOT NULL DEFAULT 0,
                    last_correct_at INTEGER NOT NULL DEFAULT 0,
                    due_at INTEGER NOT NULL DEFAULT 0,
                    stability_score REAL NOT NULL DEFAULT 0,
                    lapse_count INTEGER NOT NULL DEFAULT 0,
                    recent_error TEXT NOT NULL DEFAULT '',
                    recent_answer TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (profile_id, language, module_slug, item_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS attempts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    module_slug TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    correct INTEGER NOT NULL,
                    slow INTEGER NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    answer TEXT NOT NULL DEFAULT '',
                    error_tag TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL
                )
                """
            )
            self._ensure_column(connection, "attempts", "session_id", "TEXT NOT NULL DEFAULT ''")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS level_progress (
                    profile_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    module_slug TEXT NOT NULL,
                    level_id TEXT NOT NULL,
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    unlocked INTEGER NOT NULL DEFAULT 0,
                    completed INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (profile_id, language, module_slug, level_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS subskill_progress (
                    profile_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    module_slug TEXT NOT NULL,
                    subskill_id TEXT NOT NULL,
                    summary_json TEXT NOT NULL DEFAULT '{}',
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (profile_id, language, module_slug, subskill_id)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS study_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    profile_id TEXT NOT NULL,
                    language TEXT NOT NULL,
                    module_slug TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    queue_reason TEXT NOT NULL,
                    available_turn INTEGER NOT NULL DEFAULT 0,
                    priority REAL NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL DEFAULT 0,
                    consumed_at INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_attempts_module ON attempts(profile_id, language, module_slug, created_at DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_attempts_session ON attempts(profile_id, language, module_slug, session_id, created_at DESC)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_progress_language ON item_progress(profile_id, language, module_slug)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_lookup ON study_queue(profile_id, language, module_slug, session_id, consumed_at, available_turn)"
            )

    def get_health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "dbPath": str(self.db_path),
            "schema": "levels-v2",
        }

    def _row_map(
        self, connection: sqlite3.Connection, profile_id: str, language: str, module_slug: str
    ) -> dict[str, dict[str, Any]]:
        cursor = connection.execute(
            """
            SELECT *
            FROM item_progress
            WHERE profile_id = ? AND language = ? AND module_slug = ?
            """,
            (profile_id, language, module_slug),
        )
        rows = {}
        for row in cursor.fetchall():
            rows[row["item_id"]] = {
                "attempts": int(row["attempts"]),
                "correctAttempts": int(row["correct_attempts"]),
                "wrongAttempts": int(row["wrong_attempts"]),
                "slowCorrectAttempts": int(row["slow_correct_attempts"]),
                "currentStreak": int(row["current_streak"]),
                "bestStreak": int(row["best_streak"]),
                "avgLatencyMs": float(row["avg_latency_ms"]),
                "bestLatencyMs": float(row["best_latency_ms"]),
                "lastSeenAt": int(row["last_seen_at"]),
                "lastCorrectAt": int(row["last_correct_at"]),
                "dueAt": int(row["due_at"]),
                "stabilityScore": float(row["stability_score"]),
                "lapseCount": int(row["lapse_count"]),
                "recentError": row["recent_error"],
                "recentAnswer": row["recent_answer"],
                "createdAt": int(row["created_at"]),
                "updatedAt": int(row["updated_at"]),
            }
        return rows

    def _history_for_module(
        self, connection: sqlite3.Connection, profile_id: str, language: str, module_slug: str
    ) -> list[dict[str, Any]]:
        cursor = connection.execute(
            """
            SELECT item_id, correct, slow, latency_ms, answer, error_tag, created_at
            FROM attempts
            WHERE profile_id = ? AND language = ? AND module_slug = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (profile_id, language, module_slug, MODULE_HISTORY_LIMIT),
        )
        return [
            {
                "itemId": row["item_id"],
                "correct": bool(row["correct"]),
                "slow": bool(row["slow"]),
                "latencyMs": int(row["latency_ms"]),
                "answer": row["answer"],
                "errorTag": row["error_tag"],
                "createdAt": int(row["created_at"]),
            }
            for row in cursor.fetchall()
        ]

    def _recent_attempts(
        self, connection: sqlite3.Connection, profile_id: str, language: str, module_slug: str
    ) -> list[dict[str, Any]]:
        cursor = connection.execute(
            """
            SELECT item_id, correct, slow, latency_ms, created_at
            FROM attempts
            WHERE profile_id = ? AND language = ? AND module_slug = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (profile_id, language, module_slug, RECENT_ATTEMPT_WINDOW),
        )
        return [
            {
                "itemId": row["item_id"],
                "correct": bool(row["correct"]),
                "slow": bool(row["slow"]),
                "latencyMs": int(row["latency_ms"]),
                "createdAt": int(row["created_at"]),
            }
            for row in cursor.fetchall()
        ]

    def _recent_session_item_ids(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        language: str,
        module_slug: str,
        session_id: str,
        limit: int = 5,
    ) -> list[str]:
        cursor = connection.execute(
            """
            SELECT item_id
            FROM attempts
            WHERE profile_id = ? AND language = ? AND module_slug = ? AND session_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (profile_id, language, module_slug, session_id, limit),
        )
        return [row["item_id"] for row in cursor.fetchall()]

    def _session_turn(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        language: str,
        module_slug: str,
        session_id: str,
    ) -> int:
        row = connection.execute(
            """
            SELECT COUNT(*) AS count
            FROM attempts
            WHERE profile_id = ? AND language = ? AND module_slug = ? AND session_id = ?
            """,
            (profile_id, language, module_slug, session_id),
        ).fetchone()
        return int(row["count"] or 0)

    def _summary_for_items(
        self,
        language: str,
        module_slug: str,
        items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
        recent_attempts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        summary = summary_template(language, module_slug, len(items))
        if not items:
            return summary

        now = current_time_ms()
        stability_total = 0.0
        weighted_latency = 0.0
        correct_attempts = 0
        attempted = []
        item_ids = {item["id"] for item in items}

        for item in items:
            stats = row_map.get(item["id"], default_item_progress())
            if stats["attempts"] > 0:
                summary["seenItems"] += 1
                summary["attempts"] += stats["attempts"]
                correct_attempts += stats["correctAttempts"]
                weighted_latency += stats["avgLatencyMs"] * stats["attempts"]
                stability_total += stats["stabilityScore"]
                attempted.append(stats)
            if stats["attempts"] > 0 and stats["dueAt"] > 0 and stats["dueAt"] <= now:
                summary["dueItems"] += 1
            if stats["attempts"] >= 2 and stats["stabilityScore"] >= 0.78 and stats["dueAt"] > now:
                summary["stableItems"] += 1

        summary["newItems"] = max(0, len(items) - summary["seenItems"])
        summary["accuracy"] = (correct_attempts / summary["attempts"] * 100) if summary["attempts"] else 0
        summary["avgLatencyMs"] = weighted_latency / summary["attempts"] if summary["attempts"] else 0
        summary["mastery"] = (stability_total / len(attempted) * 100) if attempted else 0

        scoped_recent = [attempt for attempt in recent_attempts if attempt["itemId"] in item_ids][:5]
        if scoped_recent:
            recent_correct = sum(1 for attempt in scoped_recent if attempt["correct"])
            summary["recentAccuracy"] = recent_correct / len(scoped_recent) * 100
        return summary

    def _subskill_rollups(
        self,
        module: ModuleInfo,
        row_map: dict[str, dict[str, Any]],
    ) -> list[dict[str, Any]]:
        now = current_time_ms()
        rollups = []
        for subskill in module.payload.get("subskills") or []:
            related_items = [item for item in module.payload["items"] if subskill["id"] in item.get("subskillIds", [])]
            attempted = []
            due_items = 0
            stable_items = 0
            total_attempts = 0
            correct_attempts = 0
            for item in related_items:
                stats = row_map.get(item["id"], default_item_progress())
                if stats["attempts"] > 0:
                    attempted.append(stats)
                    total_attempts += stats["attempts"]
                    correct_attempts += stats["correctAttempts"]
                if stats["attempts"] > 0 and stats["dueAt"] > 0 and stats["dueAt"] <= now:
                    due_items += 1
                if stats["attempts"] >= 2 and stats["stabilityScore"] >= 0.78 and stats["dueAt"] > now:
                    stable_items += 1

            mastery = (
                sum(stats["stabilityScore"] for stats in attempted) / len(attempted) * 100 if attempted else 0
            )
            accuracy = (correct_attempts / total_attempts * 100) if total_attempts else 0
            rollups.append(
                {
                    "id": subskill["id"],
                    "label": subskill["label"],
                    "attemptedItems": len(attempted),
                    "totalItems": len(related_items),
                    "dueItems": due_items,
                    "stableItems": stable_items,
                    "mastery": round(mastery, 1),
                    "accuracy": round(accuracy, 1),
                }
            )
        return rollups

    def _level_pass_ratio(
        self,
        items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
        min_stability: float,
    ) -> float:
        if not items:
            return 0
        qualified = 0
        for item in items:
            stats = row_map.get(item["id"], default_item_progress())
            if stats["attempts"] >= 2 and stats["stabilityScore"] >= min_stability:
                qualified += 1
        return qualified / len(items)

    def _subskill_floor_for_items(
        self,
        module: ModuleInfo,
        items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
    ) -> float:
        if not items:
            return 100.0

        item_ids = {item["id"] for item in items}
        subskill_scores: list[float] = []
        for subskill in module.payload.get("subskills") or []:
            related_items = [
                item
                for item in module.payload["items"]
                if item["id"] in item_ids and subskill["id"] in item.get("subskillIds", [])
            ]
            if not related_items:
                continue

            attempted = [
                row_map.get(item["id"], default_item_progress())
                for item in related_items
                if row_map.get(item["id"], default_item_progress())["attempts"] > 0
            ]
            if not attempted:
                continue

            mastery = sum(stats["stabilityScore"] for stats in attempted) / len(attempted) * 100
            subskill_scores.append(mastery)

        return min(subskill_scores) if subskill_scores else 100.0

    def _level_status(
        self,
        language: str,
        module: ModuleInfo,
        row_map: dict[str, dict[str, Any]],
        recent_attempts: list[dict[str, Any]],
        subskill_rollups: list[dict[str, Any]],
    ) -> dict[str, Any]:
        recent_accuracy = (
            sum(1 for attempt in recent_attempts[:RECENT_ATTEMPT_WINDOW] if attempt["correct"])
            / max(1, len(recent_attempts[:RECENT_ATTEMPT_WINDOW]))
            * 100
            if recent_attempts
            else 0
        )

        levels = []
        unlocked_ids: list[str] = []
        completed_levels = 0
        previous_completed = True
        current_level_id = module.levels[0].id if module.levels else ""

        for level in module.levels:
            level_items = [item for item in module.payload["items"] if item["levelId"] == level.id]
            summary = self._summary_for_items(language, module.slug, level_items, row_map, recent_attempts)
            stable_ratio = summary["stableItems"] / max(1, summary["totalItems"])
            level_subskill_floor = self._subskill_floor_for_items(module, level_items, row_map)

            if level.order == 1:
                completed = self._level_pass_ratio(level_items, row_map, 0.65) >= 0.8
            elif level.order == 2:
                completed = self._level_pass_ratio(level_items, row_map, 0.72) >= 0.8
            elif level.order == 3:
                completed = self._level_pass_ratio(level_items, row_map, 0.78) >= 0.8 and recent_accuracy >= 85
            else:
                completed = summary["mastery"] >= 85 and stable_ratio >= 0.7 and level_subskill_floor >= 70

            unlocked = True if level.order == 1 else previous_completed
            levels.append(
                {
                    "id": level.id,
                    "order": level.order,
                    "title": level.title,
                    "summary": level.summary,
                    "targetItems": level.target_items or len(level_items),
                    "entryCriteria": level.entry_criteria,
                    "exitCriteria": level.exit_criteria,
                    "unlocked": unlocked,
                    "completed": completed,
                    "summaryStats": summary,
                }
            )
            if unlocked:
                unlocked_ids.append(level.id)
            if unlocked and not completed and current_level_id == module.levels[0].id:
                current_level_id = level.id
            if completed:
                completed_levels += 1
            previous_completed = completed

        if unlocked_ids:
            last_unlocked = unlocked_ids[-1]
            if all(level["completed"] for level in levels if level["unlocked"]):
                current_level_id = last_unlocked
            elif current_level_id == module.levels[0].id and levels[0]["completed"] is True:
                for level in levels:
                    if level["unlocked"] and not level["completed"]:
                        current_level_id = level["id"]
                        break

        current_level = next((level for level in levels if level["id"] == current_level_id), levels[0] if levels else None)
        for level in levels:
            level["isCurrent"] = bool(current_level and level["id"] == current_level["id"])

        return {
            "currentLevelId": current_level["id"] if current_level else "",
            "currentLevelTitle": current_level["title"] if current_level else "",
            "currentLevelOrder": current_level["order"] if current_level else 1,
            "unlockedLevelIds": unlocked_ids,
            "unlockedCount": len(unlocked_ids),
            "completedLevels": completed_levels,
            "totalLevels": len(levels),
            "completed": completed_levels == len(levels) and bool(levels),
            "recentAccuracyWindow": round(recent_accuracy, 1),
            "levels": levels,
        }

    def _sync_rollups(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        language: str,
        module: ModuleInfo,
        level_status: dict[str, Any],
        subskill_rollups: list[dict[str, Any]],
    ) -> None:
        now_ms = current_time_ms()
        connection.execute(
            "DELETE FROM level_progress WHERE profile_id = ? AND language = ? AND module_slug = ?",
            (profile_id, language, module.slug),
        )
        connection.execute(
            "DELETE FROM subskill_progress WHERE profile_id = ? AND language = ? AND module_slug = ?",
            (profile_id, language, module.slug),
        )
        for level in level_status["levels"]:
            connection.execute(
                """
                INSERT INTO level_progress (
                    profile_id, language, module_slug, level_id, summary_json, unlocked, completed, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    language,
                    module.slug,
                    level["id"],
                    json.dumps(level["summaryStats"], ensure_ascii=False, separators=(",", ":")),
                    1 if level["unlocked"] else 0,
                    1 if level["completed"] else 0,
                    now_ms,
                ),
            )
        for subskill in subskill_rollups:
            connection.execute(
                """
                INSERT INTO subskill_progress (
                    profile_id, language, module_slug, subskill_id, summary_json, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    language,
                    module.slug,
                    subskill["id"],
                    json.dumps(subskill, ensure_ascii=False, separators=(",", ":")),
                    now_ms,
                ),
            )

    def _module_snapshot(
        self,
        connection: sqlite3.Connection,
        language: str,
        module: ModuleInfo,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> dict[str, Any]:
        row_map = self._row_map(connection, profile_id, language, module.slug)
        recent_attempts = self._recent_attempts(connection, profile_id, language, module.slug)
        summary = self._summary_for_items(language, module.slug, module.payload["items"], row_map, recent_attempts)
        subskill_rollups = self._subskill_rollups(module, row_map)
        level_status = self._level_status(language, module, row_map, recent_attempts, subskill_rollups)
        history = self._history_for_module(connection, profile_id, language, module.slug)
        self._sync_rollups(connection, profile_id, language, module, level_status, subskill_rollups)
        return {
            "language": language,
            "module": module.slug,
            "summary": summary,
            "items": row_map,
            "history": history,
            "levelStatus": level_status,
            "subskillRollups": subskill_rollups,
            "dueCounts": {
                "dueItems": summary["dueItems"],
                "newItems": summary["newItems"],
                "stableItems": summary["stableItems"],
            },
        }

    def dashboard(self, language: str, profile_id: str = DEFAULT_PROFILE_ID) -> dict[str, Any]:
        with self._connect() as connection:
            modules = []
            due_now = 0
            stable_total = 0
            attempts_total = 0
            weighted_accuracy = 0.0

            for module in self.curriculum.iter_modules(language):
                snapshot = self._module_snapshot(connection, language, module, profile_id)
                summary = snapshot["summary"]
                due_now += summary["dueItems"]
                stable_total += summary["stableItems"]
                attempts_total += summary["attempts"]
                weighted_accuracy += summary["accuracy"] * summary["attempts"]
                modules.append(
                    {
                        "slug": module.slug,
                        "title": module.title,
                        "shortTitle": module.short_title,
                        "summary": summary,
                        "levelStatus": snapshot["levelStatus"],
                        "dueCounts": snapshot["dueCounts"],
                    }
                )

            weak_modules = sorted(
                modules,
                key=lambda candidate: (
                    -(candidate["summary"]["dueItems"] * 4 + candidate["summary"]["newItems"]),
                    candidate["summary"]["mastery"],
                ),
            )[:5]

            return {
                "language": language,
                "dueNow": due_now,
                "stableItems": stable_total,
                "attempts": attempts_total,
                "accuracy": weighted_accuracy / attempts_total if attempts_total else 0,
                "modules": modules,
                "weakModules": weak_modules,
            }

    def module_progress(
        self, language: str, module: ModuleInfo, profile_id: str = DEFAULT_PROFILE_ID
    ) -> dict[str, Any]:
        with self._connect() as connection:
            return self._module_snapshot(connection, language, module, profile_id)

    def _queue_retry(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        language: str,
        module_slug: str,
        session_id: str,
        item_id: str,
        queue_reason: str,
        available_turn: int,
        priority: float,
    ) -> None:
        now_ms = current_time_ms()
        connection.execute(
            """
            DELETE FROM study_queue
            WHERE profile_id = ? AND language = ? AND module_slug = ? AND session_id = ? AND item_id = ? AND consumed_at = 0
            """,
            (profile_id, language, module_slug, session_id, item_id),
        )
        connection.execute(
            """
            INSERT INTO study_queue (
                profile_id, language, module_slug, session_id, item_id, queue_reason,
                available_turn, priority, created_at, updated_at, consumed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                profile_id,
                language,
                module_slug,
                session_id,
                item_id,
                queue_reason,
                available_turn,
                priority,
                now_ms,
                now_ms,
            ),
        )

    def _consume_queue_candidate(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        language: str,
        module_slug: str,
        session_id: str,
        turn: int,
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT *
            FROM study_queue
            WHERE profile_id = ? AND language = ? AND module_slug = ? AND session_id = ?
              AND consumed_at = 0 AND available_turn <= ?
            ORDER BY priority DESC, created_at ASC, id ASC
            LIMIT 1
            """,
            (profile_id, language, module_slug, session_id, turn),
        ).fetchone()
        if row is None:
            return None
        now_ms = current_time_ms()
        connection.execute(
            "UPDATE study_queue SET consumed_at = ?, updated_at = ? WHERE id = ?",
            (now_ms, now_ms, int(row["id"])),
        )
        return {
            "itemId": row["item_id"],
            "queueReason": row["queue_reason"],
        }

    def _pending_queue_item_ids(
        self,
        connection: sqlite3.Connection,
        profile_id: str,
        language: str,
        module_slug: str,
        session_id: str,
        turn: int,
    ) -> set[str]:
        cursor = connection.execute(
            """
            SELECT item_id
            FROM study_queue
            WHERE profile_id = ? AND language = ? AND module_slug = ? AND session_id = ?
              AND consumed_at = 0 AND available_turn > ?
            """,
            (profile_id, language, module_slug, session_id, turn),
        )
        return {row["item_id"] for row in cursor.fetchall()}

    def _new_items_seen_today(
        self,
        current_level_items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
    ) -> int:
        threshold = start_of_day_ms()
        count = 0
        for item in current_level_items:
            stats = row_map.get(item["id"])
            if stats and stats["createdAt"] >= threshold:
                count += 1
        return count

    def _overdue_weak_candidates(
        self,
        unlocked_items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
        recent_ids: list[str],
        blocked_ids: set[str] | None = None,
    ) -> list[tuple[dict[str, Any], float]]:
        now = current_time_ms()
        candidates = []
        blocked = blocked_ids or set()
        for item in unlocked_items:
            if item["id"] in blocked:
                continue
            stats = row_map.get(item["id"], default_item_progress())
            if stats["attempts"] <= 0:
                continue
            is_due = stats["dueAt"] > 0 and stats["dueAt"] <= now
            is_weak = stats["stabilityScore"] < 0.74 or stats["wrongAttempts"] > stats["correctAttempts"] * 0.3
            if not is_due and not is_weak:
                continue
            weight = 9
            if is_due:
                weight += 8 + min(10, max(0, now - stats["dueAt"]) / 60000)
            weight += (1 - stats["stabilityScore"]) * 10
            weight += max(0, stats["wrongAttempts"] - stats["correctAttempts"] * 0.2) * 0.8
            if item["id"] in recent_ids:
                weight -= 5
            candidates.append((item, max(1, weight)))
        return candidates

    def _new_level_candidates(
        self,
        current_level_items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
        recent_ids: list[str],
        blocked_ids: set[str] | None = None,
    ) -> list[tuple[dict[str, Any], float]]:
        candidates = []
        blocked = blocked_ids or set()
        for item in current_level_items:
            if item["id"] in blocked:
                continue
            stats = row_map.get(item["id"], default_item_progress())
            if stats["attempts"] > 0:
                continue
            weight = 6 - min(3, item.get("difficulty", 1) * 0.3)
            if item["id"] in recent_ids:
                weight -= 3
            candidates.append((item, max(1, weight)))
        return candidates

    def _maintenance_candidates(
        self,
        unlocked_items: list[dict[str, Any]],
        row_map: dict[str, dict[str, Any]],
        recent_ids: list[str],
        blocked_ids: set[str] | None = None,
    ) -> list[tuple[dict[str, Any], float]]:
        now = current_time_ms()
        candidates = []
        blocked = blocked_ids or set()
        for item in unlocked_items:
            if item["id"] in blocked:
                continue
            stats = row_map.get(item["id"], default_item_progress())
            if stats["attempts"] <= 0:
                continue
            weight = 2 + (1 - stats["stabilityScore"]) * 4
            if 0 < stats["dueAt"] - now <= 15 * 60 * 1000:
                weight += 3
            if item["id"] in recent_ids:
                weight -= 4
            candidates.append((item, max(0.5, weight)))
        return candidates

    def next_card(
        self,
        language: str,
        module: ModuleInfo,
        session_id: str,
        profile_id: str = DEFAULT_PROFILE_ID,
    ) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            snapshot = self._module_snapshot(connection, language, module, profile_id)
            row_map = snapshot["items"]
            level_status = snapshot["levelStatus"]
            current_level_id = level_status["currentLevelId"] or module.levels[0].id
            unlocked_ids = set(level_status["unlockedLevelIds"]) or {current_level_id}
            current_level_items = [item for item in module.payload["items"] if item["levelId"] == current_level_id]
            unlocked_items = [item for item in module.payload["items"] if item["levelId"] in unlocked_ids]
            turn = self._session_turn(connection, profile_id, language, module.slug, session_id)
            recent_ids = self._recent_session_item_ids(connection, profile_id, language, module.slug, session_id)

            queued = self._consume_queue_candidate(connection, profile_id, language, module.slug, session_id, turn)
            if queued is not None:
                item = self.curriculum.get_item(language, module.slug, queued["itemId"])
                return {
                    **snapshot,
                    "sessionId": session_id,
                    "turn": turn,
                    "queueReason": queued["queueReason"],
                    "card": item,
                }

            blocked_ids = self._pending_queue_item_ids(
                connection, profile_id, language, module.slug, session_id, turn
            )
            overdue = self._overdue_weak_candidates(unlocked_items, row_map, recent_ids, blocked_ids)
            new_items = self._new_level_candidates(current_level_items, row_map, recent_ids, blocked_ids)
            maintenance_pool = [item for item in unlocked_items if item["levelId"] != current_level_id] or unlocked_items
            maintenance = self._maintenance_candidates(maintenance_pool, row_map, recent_ids, blocked_ids)

            if self._new_items_seen_today(current_level_items, row_map) >= DAILY_NEW_CAP:
                new_items = []

            buckets = []
            if overdue:
                buckets.append(("due-weak", 60))
            if new_items:
                buckets.append(("new-current-level", 25))
            if maintenance:
                buckets.append(("maintenance-challenge", 15))

            if not buckets:
                card = current_level_items[0] if current_level_items else module.payload["items"][0]
                return {
                    **snapshot,
                    "sessionId": session_id,
                    "turn": turn,
                    "queueReason": "maintenance-challenge",
                    "card": card,
                }

            chosen_bucket = choose_weighted(buckets)
            if chosen_bucket == "due-weak":
                card = choose_weighted(overdue)
            elif chosen_bucket == "new-current-level":
                card = choose_weighted(new_items)
            else:
                card = choose_weighted(maintenance)

            if card is None:
                card = current_level_items[0] if current_level_items else module.payload["items"][0]
            return {
                **snapshot,
                "sessionId": session_id,
                "turn": turn,
                "queueReason": chosen_bucket or "maintenance-challenge",
                "card": card,
            }

    def reset_module(
        self, language: str, module: ModuleInfo, profile_id: str = DEFAULT_PROFILE_ID
    ) -> dict[str, Any]:
        with self._connect() as connection:
            with connection:
                connection.execute(
                    "DELETE FROM item_progress WHERE profile_id = ? AND language = ? AND module_slug = ?",
                    (profile_id, language, module.slug),
                )
                connection.execute(
                    "DELETE FROM attempts WHERE profile_id = ? AND language = ? AND module_slug = ?",
                    (profile_id, language, module.slug),
                )
                connection.execute(
                    "DELETE FROM level_progress WHERE profile_id = ? AND language = ? AND module_slug = ?",
                    (profile_id, language, module.slug),
                )
                connection.execute(
                    "DELETE FROM subskill_progress WHERE profile_id = ? AND language = ? AND module_slug = ?",
                    (profile_id, language, module.slug),
                )
                connection.execute(
                    "DELETE FROM study_queue WHERE profile_id = ? AND language = ? AND module_slug = ?",
                    (profile_id, language, module.slug),
                )
        return self.module_progress(language, module, profile_id)

    def record_attempt(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValidationError("Payload must be a JSON object.")

        language = self.curriculum.validate_language(payload.get("language"))
        module = self.curriculum.validate_module(language, payload.get("module"))
        item_id = self.curriculum.validate_item(language, module.slug, payload.get("itemId"))
        session_id = self.curriculum.validate_session_id(payload.get("sessionId"))

        correct = bool(payload.get("correct"))
        slow = bool(payload.get("slow"))
        latency_ms = int(clamp(number_or(payload.get("latencyMs"), 0), 0, 300000))
        answer = normalize_text(payload.get("answer"))[:160]
        error_tag = normalize_text(payload.get("errorTag"))[:96]
        now_ms = current_time_ms()
        profile_id = DEFAULT_PROFILE_ID

        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT *
                FROM item_progress
                WHERE profile_id = ? AND language = ? AND module_slug = ? AND item_id = ?
                """,
                (profile_id, language, module.slug, item_id),
            ).fetchone()

            current = default_item_progress() if row is None else {
                "attempts": int(row["attempts"]),
                "correctAttempts": int(row["correct_attempts"]),
                "wrongAttempts": int(row["wrong_attempts"]),
                "slowCorrectAttempts": int(row["slow_correct_attempts"]),
                "currentStreak": int(row["current_streak"]),
                "bestStreak": int(row["best_streak"]),
                "avgLatencyMs": float(row["avg_latency_ms"]),
                "bestLatencyMs": float(row["best_latency_ms"]),
                "lastSeenAt": int(row["last_seen_at"]),
                "lastCorrectAt": int(row["last_correct_at"]),
                "dueAt": int(row["due_at"]),
                "stabilityScore": float(row["stability_score"]),
                "lapseCount": int(row["lapse_count"]),
                "recentError": row["recent_error"],
                "recentAnswer": row["recent_answer"],
                "createdAt": int(row["created_at"]),
                "updatedAt": int(row["updated_at"]),
            }

            attempts = current["attempts"] + 1
            correct_attempts = current["correctAttempts"] + (1 if correct else 0)
            wrong_attempts = current["wrongAttempts"] + (0 if correct else 1)
            slow_correct_attempts = current["slowCorrectAttempts"] + (1 if correct and slow else 0)
            current_streak = current["currentStreak"] + 1 if correct else 0
            best_streak = max(current["bestStreak"], current_streak)
            avg_latency_ms = ((current["avgLatencyMs"] * current["attempts"]) + latency_ms) / attempts if attempts else latency_ms
            best_latency_ms = current["bestLatencyMs"]
            if correct and latency_ms:
                best_latency_ms = latency_ms if not best_latency_ms else min(best_latency_ms, latency_ms)

            stability_delta = (
                0.14 + min(current_streak, 4) * 0.03 - (0.06 if slow else 0)
                if correct
                else -(0.2 + min(current["lapseCount"], 4) * 0.02)
            )
            stability_score = clamp(current["stabilityScore"] + stability_delta, 0, 1)
            lapse_count = current["lapseCount"] + (0 if correct else 1)

            if correct:
                base_minutes = 14 if slow else 38
                multiplier = 1 + current_streak * 0.6 + stability_score * 4.2
                due_at = now_ms + int(base_minutes * multiplier * 60000)
            else:
                due_at = now_ms + int((3 + min(lapse_count, 5)) * 60000)

            connection.execute(
                """
                INSERT INTO item_progress (
                    profile_id, language, module_slug, item_id, attempts, correct_attempts, wrong_attempts,
                    slow_correct_attempts, current_streak, best_streak, avg_latency_ms, best_latency_ms,
                    last_seen_at, last_correct_at, due_at, stability_score, lapse_count, recent_error,
                    recent_answer, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(profile_id, language, module_slug, item_id) DO UPDATE SET
                    attempts = excluded.attempts,
                    correct_attempts = excluded.correct_attempts,
                    wrong_attempts = excluded.wrong_attempts,
                    slow_correct_attempts = excluded.slow_correct_attempts,
                    current_streak = excluded.current_streak,
                    best_streak = excluded.best_streak,
                    avg_latency_ms = excluded.avg_latency_ms,
                    best_latency_ms = excluded.best_latency_ms,
                    last_seen_at = excluded.last_seen_at,
                    last_correct_at = excluded.last_correct_at,
                    due_at = excluded.due_at,
                    stability_score = excluded.stability_score,
                    lapse_count = excluded.lapse_count,
                    recent_error = excluded.recent_error,
                    recent_answer = excluded.recent_answer,
                    updated_at = excluded.updated_at
                """,
                (
                    profile_id,
                    language,
                    module.slug,
                    item_id,
                    attempts,
                    correct_attempts,
                    wrong_attempts,
                    slow_correct_attempts,
                    current_streak,
                    best_streak,
                    avg_latency_ms,
                    best_latency_ms,
                    now_ms,
                    now_ms if correct else current["lastCorrectAt"],
                    due_at,
                    stability_score,
                    lapse_count,
                    "" if correct else error_tag,
                    answer,
                    now_ms if row is None else current["createdAt"],
                    now_ms,
                ),
            )
            connection.execute(
                """
                INSERT INTO attempts (
                    profile_id, language, module_slug, item_id, session_id, correct, slow, latency_ms, answer, error_tag, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    profile_id,
                    language,
                    module.slug,
                    item_id,
                    session_id,
                    1 if correct else 0,
                    1 if slow else 0,
                    latency_ms,
                    answer,
                    error_tag,
                    now_ms,
                ),
            )

            session_turn = self._session_turn(connection, profile_id, language, module.slug, session_id)
            if not correct:
                self._queue_retry(
                    connection,
                    profile_id,
                    language,
                    module.slug,
                    session_id,
                    item_id,
                    "queued-review",
                    session_turn + 2,
                    12,
                )
            elif slow:
                self._queue_retry(
                    connection,
                    profile_id,
                    language,
                    module.slug,
                    session_id,
                    item_id,
                    "queued-slow-review",
                    session_turn + 4,
                    8,
                )

            snapshot = self._module_snapshot(connection, language, module, profile_id)
            connection.commit()
            item_progress = snapshot["items"].get(item_id, default_item_progress())

            return {
                "language": language,
                "module": module.slug,
                "itemProgress": item_progress,
                "summary": snapshot["summary"],
                "history": snapshot["history"],
                "levelStatus": snapshot["levelStatus"],
                "subskillRollups": snapshot["subskillRollups"],
                "dueCounts": snapshot["dueCounts"],
            }


class StudyHTTPServer(ThreadingHTTPServer):
    """Typed server with store and static-root references."""

    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_class: type[SimpleHTTPRequestHandler],
        store: ProgressStore,
        curriculum: Curriculum,
        static_root: str | Path,
    ):
        self.store = store
        self.curriculum = curriculum
        self.static_root = Path(static_root)
        super().__init__(server_address, handler_class)


class StudyRequestHandler(SimpleHTTPRequestHandler):
    """Serves static files and the shared progress API."""

    server_version = "StudySuite/2.0"

    def __init__(self, *args: Any, directory: str | None = None, **kwargs: Any):
        super().__init__(*args, directory=str(Path.cwd()), **kwargs)

    def translate_path(self, path: str) -> str:
        relative = urlsplit(path).path.lstrip("/")
        return str((self.server.static_root / relative).resolve())

    def log_message(self, format_string: str, *args: Any) -> None:
        LOG.info("%s - %s", self.address_string(), format_string % args)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT.value)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/health":
            self._write_json(HTTPStatus.OK, self.server.store.get_health(), send_body=False)
            return
        if path == "/api/dashboard":
            self._handle_dashboard(send_body=False)
            return
        if path == "/api/module-progress":
            self._handle_module_progress(send_body=False)
            return
        if path == "/api/next-card":
            self._handle_next_card(send_body=False)
            return
        super().do_HEAD()

    def do_GET(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/health":
            self._write_json(HTTPStatus.OK, self.server.store.get_health())
            return
        if path == "/api/dashboard":
            self._handle_dashboard()
            return
        if path == "/api/module-progress":
            self._handle_module_progress()
            return
        if path == "/api/next-card":
            self._handle_next_card()
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        path = urlsplit(self.path).path
        if path == "/api/attempt":
            self._handle_attempt()
            return
        if path == "/api/reset":
            self._handle_reset()
            return
        self._write_error(HTTPStatus.NOT_FOUND, "Not found.")

    def _query(self) -> dict[str, list[str]]:
        return parse_qs(urlsplit(self.path).query)

    def _require_language(self) -> str:
        query = self._query()
        language = query.get("language", [""])[0]
        return self.server.curriculum.validate_language(language)

    def _handle_dashboard(self, send_body: bool = True) -> None:
        try:
            language = self._require_language()
        except ValidationError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        payload = self.server.store.dashboard(language)
        self._write_json(HTTPStatus.OK, payload, send_body=send_body)

    def _handle_module_progress(self, send_body: bool = True) -> None:
        try:
            language = self._require_language()
            query = self._query()
            module = self.server.curriculum.validate_module(language, query.get("module", [""])[0])
        except ValidationError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, str(exc))
            return

        payload = self.server.store.module_progress(language, module)
        self._write_json(HTTPStatus.OK, payload, send_body=send_body)

    def _handle_next_card(self, send_body: bool = True) -> None:
        try:
            language = self._require_language()
            query = self._query()
            module = self.server.curriculum.validate_module(language, query.get("module", [""])[0])
            session_id = self.server.curriculum.validate_session_id(query.get("sessionId", [""])[0])
        except ValidationError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, str(exc))
            return

        payload = self.server.store.next_card(language, module, session_id)
        self._write_json(HTTPStatus.OK, payload, send_body=send_body)

    def _handle_attempt(self) -> None:
        try:
            payload = self._read_json_body()
            response = self.server.store.record_attempt(payload)
        except ValidationError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except json.JSONDecodeError:
            self._write_error(HTTPStatus.BAD_REQUEST, "Request body must be valid JSON.")
            return
        except sqlite3.Error as exc:
            LOG.exception("Failed to store attempt.")
            self._write_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"Database failure: {exc}")
            return

        self._write_json(HTTPStatus.OK, response)

    def _handle_reset(self) -> None:
        try:
            payload = self._read_json_body()
            if not isinstance(payload, dict):
                raise ValidationError("Payload must be a JSON object.")
            language = self.server.curriculum.validate_language(payload.get("language"))
            module = self.server.curriculum.validate_module(language, payload.get("module"))
            response = self.server.store.reset_module(language, module)
        except ValidationError as exc:
            self._write_error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except json.JSONDecodeError:
            self._write_error(HTTPStatus.BAD_REQUEST, "Request body must be valid JSON.")
            return
        except sqlite3.Error as exc:
            LOG.exception("Failed to reset module.")
            self._write_error(HTTPStatus.INTERNAL_SERVER_ERROR, f"Database failure: {exc}")
            return

        self._write_json(HTTPStatus.OK, response)

    def _read_json_body(self) -> Any:
        content_length_header = self.headers.get("Content-Length")
        if content_length_header is None:
            raise ValidationError("Content-Length header is required.")

        try:
            content_length = int(content_length_header, 10)
        except ValueError as exc:
            raise ValidationError("Content-Length header must be a non-negative integer.") from exc

        if content_length < 0 or content_length > MAX_REQUEST_BYTES:
            raise ValidationError("Request body is too large.")

        body = self.rfile.read(content_length)
        return json.loads(body.decode("utf-8"))

    def _write_json(self, status: HTTPStatus, payload: Any, send_body: bool = True) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status.value)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def _write_error(self, status: HTTPStatus, message: str) -> None:
        self._write_json(status, {"error": message, "status": status.value})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Serve the serious study suite.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="Run the combined static and API server.")
    serve_parser.add_argument("--host", default="127.0.0.1", help="Bind host. Default: 127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8790, help="Bind port. Default: 8790")
    serve_parser.add_argument(
        "--db-path",
        default="/var/lib/study-suite/progress.db",
        help="SQLite database path.",
    )
    serve_parser.add_argument(
        "--static-root",
        default=str(Path(__file__).resolve().parent.parent),
        help="Static root to serve. Default: repository root.",
    )
    serve_parser.add_argument(
        "--content-root",
        default=str(Path(__file__).resolve().parent.parent / "suite" / "data"),
        help="Curriculum JSON directory.",
    )
    return parser


def serve(args: argparse.Namespace) -> int:
    curriculum = Curriculum(args.content_root)
    store = ProgressStore(args.db_path, curriculum)
    server = StudyHTTPServer(
        (args.host, args.port),
        StudyRequestHandler,
        store,
        curriculum,
        args.static_root,
    )
    LOG.info("Serving study suite on http://%s:%s", args.host, args.port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        LOG.info("Shutdown requested.")
    finally:
        server.server_close()
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    if args.command == "serve":
        return serve(args)
    parser.error(f"Unsupported command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
