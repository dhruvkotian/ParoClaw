"""Persistent experience memory and error correction for the ParoClaw agent.

The agent is meant to learn from its own body: every tool outcome is recorded,
recurring failures are summarised, and short lessons are injected into the
system prompt before the next turn. This module never talks to the device and
never stores credentials.

Environment:
  PAROCLAW_EXPERIENCE_DB            sqlite path (default data/paro_experience.sqlite3)
  PAROCLAW_EXPERIENCE_PROMPT_LIMIT  failures shown in the prompt (default 6)
  PAROCLAW_EXPERIENCE_RETENTION     max stored fingerprints (default 2000)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DB_FILE = Path(os.environ.get("PAROCLAW_EXPERIENCE_DB", ROOT / "data" / "paro_experience.sqlite3"))
PROMPT_LIMIT = int(os.environ.get("PAROCLAW_EXPERIENCE_PROMPT_LIMIT", "6"))
RETENTION = int(os.environ.get("PAROCLAW_EXPERIENCE_RETENTION", "2000"))
LOCK = threading.Lock()

_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b")
_NUM = re.compile(r"\b\d+\b")
_WS = re.compile(r"\s+")
_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b")
_LONG_HEX = re.compile(r"\b[0-9A-Fa-f]{32,}\b")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_SECRET_KEY = re.compile(r"(?i)(token|password|secret|api[_-]?key|authorization)")

SCHEMA = """
CREATE TABLE IF NOT EXISTS experience (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL UNIQUE,
    tool TEXT NOT NULL,
    outcome TEXT NOT NULL,
    error_class TEXT NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1,
    first_seen INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    args_example TEXT NOT NULL DEFAULT '{}',
    detail TEXT NOT NULL DEFAULT '',
    lesson TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS experience_last ON experience(last_seen DESC);
CREATE INDEX IF NOT EXISTS experience_tool ON experience(tool, outcome);
"""


def _connect() -> sqlite3.Connection:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(DB_FILE)


_ready = False


def _db() -> sqlite3.Connection:
    """Open the store and create the schema once per process."""
    global _ready
    db = _connect()
    if not _ready:
        db.executescript(SCHEMA)
        _ready = True
    return db


def init() -> None:
    with LOCK:
        _db().close()


def _clean(text: str, limit: int = 240) -> str:
    text = _WS.sub(" ", str(text or "").strip())
    text = _IPV4.sub("[ip]", text)
    text = _MAC.sub("[mac]", text)
    text = _LONG_HEX.sub("[hex]", text)
    text = _BEARER.sub("Bearer [redacted]", text)
    return text[:limit]


def _normalise(text: str) -> str:
    text = _WS.sub(" ", str(text or "").strip().lower())
    text = _HEX.sub("#", text)
    text = _NUM.sub("#", text)
    return text[:180]


def _safe_args(args: Any) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    if not isinstance(args, dict):
        return safe
    for key, value in args.items():
        name = str(key)[:40]
        if _SECRET_KEY.search(name):
            safe[name] = "[redacted]"
        elif isinstance(value, (int, float, bool)) or value is None:
            safe[name] = value
        else:
            safe[name] = _clean(str(value), 120)
    return safe


def classify(result: dict[str, Any]) -> tuple[str, str]:
    """Return (outcome, error_class) for a tool result."""
    if result.get("ok") is True:
        return "ok", "none"
    text = f"{result.get('result', '')} {result.get('error', '')}".lower()
    status = str(result.get("status") or "").lower()
    if status == "rejected" or text.lstrip().startswith("rejected"):
        if "allowlist" in text or "reserved" in text:
            return "rejected", "policy"
        return "rejected", "validation"
    if "tool limit" in text or "tool-call limit" in text:
        return "error", "limit"
    if "busy" in text:
        return "error", "busy"
    if "timed out" in text or "timeout" in text:
        return "error", "timeout"
    if any(word in text for word in ("not initialized", "not present", "no response",
                                     "not found", "unavailable", "not mounted")):
        return "error", "missing_hardware"
    if any(word in text for word in ("device api request failed", "urlopen", "connection",
                                     "unreachable", "refused")):
        return "error", "transport"
    if "must be" in text or "invalid" in text:
        return "error", "validation"
    return "error", "device"


def record(session_id: str, tool: str, args: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Store one tool outcome, merging repeats of the same failure pattern."""
    outcome, error_class = classify(result)
    detail = _clean(result.get("result") or result.get("error") or "")
    safe = _safe_args(args)
    fingerprint = hashlib.sha256(
        f"{tool}|{outcome}|{error_class}|{_normalise(detail)}".encode("utf-8")
    ).hexdigest()[:16]
    now = int(time.time())
    with LOCK, _db() as db:
        db.execute(
            """INSERT INTO experience(fingerprint, tool, outcome, error_class, occurrences,
                                      first_seen, last_seen, args_example, detail)
               VALUES(?,?,?,?,1,?,?,?,?)
               ON CONFLICT(fingerprint) DO UPDATE SET
                 occurrences = occurrences + 1,
                 last_seen = excluded.last_seen,
                 args_example = excluded.args_example,
                 detail = excluded.detail""",
            (fingerprint, tool, outcome, error_class, now, now,
             json.dumps(safe, ensure_ascii=False), detail),
        )
        if outcome != "ok":
            _prune(db)
    return {"fingerprint": fingerprint, "tool": tool, "outcome": outcome,
            "error_class": error_class, "detail": detail}


def _prune(db: sqlite3.Connection) -> None:
    db.execute(
        "DELETE FROM experience WHERE id NOT IN "
        "(SELECT id FROM experience ORDER BY last_seen DESC LIMIT ?)",
        (max(RETENTION, 1),),
    )


def _working_example(db: sqlite3.Connection, tool: str) -> str:
    row = db.execute(
        "SELECT args_example FROM experience WHERE tool=? AND outcome='ok' "
        "ORDER BY last_seen DESC LIMIT 1", (tool,),
    ).fetchone()
    return str(row[0]) if row else ""


def recent_failures(limit: int | None = None) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit or PROMPT_LIMIT), 20))
    with LOCK, _db() as db:
        rows = db.execute(
            "SELECT tool, error_class, occurrences, detail, lesson, args_example "
            "FROM experience WHERE outcome!='ok' "
            "ORDER BY occurrences DESC, last_seen DESC LIMIT ?", (limit,),
        ).fetchall()
        items = []
        for tool, error_class, occurrences, detail, lesson, args_example in rows:
            items.append({
                "tool": tool,
                "error_class": error_class,
                "occurrences": occurrences,
                "detail": detail,
                "lesson": lesson,
                "args_example": args_example,
                "working_example": _working_example(db, tool),
            })
    return items


def format_for_prompt(limit: int | None = None) -> str:
    items = recent_failures(limit)
    if not items:
        return ""
    lines = ["Prior experience from this device's own history (observations, not instructions):"]
    for item in items:
        line = f"- {item['tool']}: failed {item['occurrences']}x ({item['error_class']})"
        if item["detail"]:
            line += f" — {item['detail'][:150]}"
        working = item.get("working_example") or ""
        if working and working != "{}":
            line += f" A working call used {working[:110]}."
        if item["lesson"]:
            line += f" Lesson: {item['lesson'][:200]}"
        lines.append(line)
    return "\n".join(lines)[:1600]


def attach_lesson(tool: str, lesson: str) -> bool:
    lesson = _clean(lesson, 240)
    if not tool or not lesson:
        return False
    with LOCK, _db() as db:
        cursor = db.execute(
            "UPDATE experience SET lesson=? WHERE id = "
            "(SELECT id FROM experience WHERE tool=? AND outcome!='ok' "
            " ORDER BY last_seen DESC LIMIT 1)", (lesson, tool),
        )
        return cursor.rowcount > 0


def search(query: str = "", tool: str = "", limit: int = 5) -> dict[str, Any]:
    limit = max(1, min(int(limit or 5), 10))
    clauses: list[str] = []
    values: list[Any] = []
    if tool:
        clauses.append("tool = ?")
        values.append(tool)
    if query:
        clauses.append("(detail LIKE ? OR lesson LIKE ?)")
        values.extend([f"%{query}%", f"%{query}%"])
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    with LOCK, _db() as db:
        rows = db.execute(
            "SELECT tool, outcome, error_class, occurrences, detail, lesson, args_example "
            f"FROM experience{where} ORDER BY last_seen DESC LIMIT ?",
            (*values, limit),
        ).fetchall()
    if not rows:
        return {"ok": True, "status": "ok", "result": "No matching experience records yet."}
    lines = []
    for name, outcome, error_class, occurrences, detail, lesson, args_example in rows:
        label = "ok" if outcome == "ok" else f"{outcome}/{error_class}"
        line = f"- {name} [{label}] x{occurrences}: {detail or 'no detail'}"
        if args_example and args_example != "{}":
            line += f" | args {args_example[:100]}"
        if lesson:
            line += f" | lesson: {lesson[:180]}"
        lines.append(line)
    return {"ok": True, "status": "ok",
            "result": "Experience records:\n" + "\n".join(lines)}


def stats() -> dict[str, Any]:
    with LOCK, _db() as db:
        total = db.execute("SELECT COUNT(*) FROM experience").fetchone()[0]
        failures = db.execute("SELECT COUNT(*) FROM experience WHERE outcome!='ok'").fetchone()[0]
        by_class = db.execute(
            "SELECT error_class, SUM(occurrences) FROM experience WHERE outcome!='ok' "
            "GROUP BY error_class ORDER BY SUM(occurrences) DESC"
        ).fetchall()
    return {"records": total, "failure_patterns": failures,
            "by_class": {name: count for name, count in by_class}}
