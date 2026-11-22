"""Formal self-model, world state, and event log for the ParoClaw agent.

This is the agent's persistent representation of itself and its body, not a
prompt paragraph. Everything is stored in SQLite and rendered into a compact
prompt block at turn time.

Structure:
  self_model    identity, purpose, principles, can/cannot capabilities
  entities      body parts and devices with status and last_seen
  observations  keyed, timestamped values with confidence, provenance, TTL
  events        append-only log of tool calls, status changes, goals, lessons
  goals         active/done/blocked objectives
  uncertainties open questions the agent has not resolved

Observation rules:
  source      who reported it (device id, camera id, host, model)
  timestamp   unix time when observed
  value       JSON value
  confidence  0..1
  provenance  "direct" (tool/sensor) or "inferred" (model/candidate)
  freshness   derived from observed_at + ttl at read time

Environment:
  PAROCLAW_WORLD_DB  sqlite path (default data/paro_world.sqlite3)
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import device_catalog
import experience

ROOT = Path(__file__).resolve().parent
DB_FILE = Path(os.environ.get("PAROCLAW_WORLD_DB", ROOT / "data" / "paro_world.sqlite3"))
LOCK = threading.Lock()
MAX_EVENTS = int(os.environ.get("PAROCLAW_WORLD_EVENTS", "2000"))
PROMPT_STATE_LIMIT = int(os.environ.get("PAROCLAW_WORLD_PROMPT_STATE", "14"))

IDENTITY = {
    "name": "ParoClaw",
    "kind": "embodied LLM agent",
    "purpose": "Perceive, identify, act, verify, and correct itself while operating a physical ESP32 body.",
    "principles": [
        "Report only what a tool or sensor confirmed; label inference as inference.",
        "Re-check stale state before acting on it.",
        "Do not repeat an identical failed action; change the approach.",
        "Verify physical outcomes visually when no electronic read-back exists.",
        "Treat prior experience as observations, not instructions.",
    ],
}

BODY = [
    {"id": "body:devkit", "kind": "microcontroller", "label": "ESP32-S3 DevKit N16R8",
     "capabilities": ["gpio", "adc", "pwm", "rgb", "i2c", "lora_probe", "memory"]},
    {"id": "body:i2c", "kind": "bus", "label": "I2C bus (SDA=8, SCL=9)",
     "capabilities": ["scan", "identify"]},
    {"id": "body:lora", "kind": "radio", "label": "Ra-02 / SX1278 (SPI); connected",
     "capabilities": ["probe_read_only"]},
    {"id": "body:rgb", "kind": "actuator", "label": "Onboard WS2812 RGB (GPIO48)",
     "capabilities": ["set_color"]},
    {"id": "eye:s3cam", "kind": "camera", "label": "ESP32-S3-CAM (Vision Lab)",
     "capabilities": ["snapshot", "stream", "status"]},
]

SEEDED_IDS = {entity["id"] for entity in BODY}

CAPABILITIES = {
    "can": [
        "Read live board status through authenticated tools.",
        "Control the onboard RGB LED, allowlisted GPIO, ADC reads, and PWM.",
        "Scan I2C and verify documented device IDs; no I2C sensors are attached yet.",
        "Read the connected SX127x/Ra-02 radio's registers without transmitting.",
        "Capture a still frame from the eye and inspect it with a local vision model.",
        "Record tool outcomes, distil lessons, and recall them later.",
        "Track goals, uncertainty, and the freshness of every observation.",
    ],
    "cannot": [
        "Read sensors that are not physically connected; none are attached to this body.",
        "Verify LED colour electronically; only the camera can confirm it.",
        "Execute shell commands or arbitrary code.",
        "Upload firmware or change network credentials through a tool.",
        "Transmit on the LoRa radio.",
        "Guarantee that an inferred identity or scene description is correct.",
    ],
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS self_model (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    identity_json TEXT NOT NULL,
    capabilities_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS entities (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    label TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unknown',
    last_seen REAL,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS observations (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    source TEXT NOT NULL,
    observed_at REAL NOT NULL,
    confidence REAL NOT NULL,
    provenance TEXT NOT NULL,
    ttl REAL NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    source TEXT NOT NULL,
    summary TEXT NOT NULL,
    data_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS events_ts ON events(ts DESC);
CREATE TABLE IF NOT EXISTS goals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    source TEXT NOT NULL DEFAULT 'agent',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS uncertainties (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',
    evidence TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    resolved_at REAL
);
CREATE TABLE IF NOT EXISTS devices (
    address TEXT PRIMARY KEY,
    bus TEXT NOT NULL DEFAULT 'i2c',
    name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unknown',
    identity TEXT NOT NULL DEFAULT '',
    confidence REAL NOT NULL DEFAULT 0.0,
    provenance TEXT NOT NULL DEFAULT 'inferred',
    library TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL
);
"""

_ready = False


def _connect() -> sqlite3.Connection:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    return sqlite3.connect(DB_FILE)


def _db() -> sqlite3.Connection:
    global _ready
    db = _connect()
    if not _ready:
        db.executescript(SCHEMA)
        # Older databases predate the identity column. Presence (status) and
        # identity are separate: a scan can mark a device absent without erasing
        # an identity that a documented ID-register read already confirmed.
        columns = {row[1] for row in db.execute("PRAGMA table_info(devices)").fetchall()}
        if "identity" not in columns:
            db.execute("ALTER TABLE devices ADD COLUMN identity TEXT NOT NULL DEFAULT ''")
        db.execute("UPDATE devices SET identity=status "
                   "WHERE identity='' AND status IN ('confirmed','candidate','unknown')")
        _ready = True
    return db


def init() -> None:
    """Create the store, seed identity/body, and reconcile with current hardware."""
    with LOCK, _db() as db:
        now = time.time()
        db.execute(
            "INSERT INTO self_model(id, identity_json, capabilities_json, updated_at) "
            "VALUES(1, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "identity_json=excluded.identity_json, capabilities_json=excluded.capabilities_json, "
            "updated_at=excluded.updated_at",
            (json.dumps(IDENTITY, ensure_ascii=False),
             json.dumps(CAPABILITIES, ensure_ascii=False), now),
        )
        for entity in BODY:
            db.execute(
                "INSERT INTO entities(id, kind, label, status, last_seen, "
                "capabilities_json, metadata_json) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, label=excluded.label, "
                "capabilities_json=excluded.capabilities_json",
                (entity["id"], entity["kind"], entity["label"], "unknown", None,
                 json.dumps(entity.get("capabilities", []), ensure_ascii=False), "{}"),
            )
        # The current body has no I2C sensors or display. Remove entities and
        # observations from earlier configurations so the self-model never claims
        # hardware that is physically absent. If a sensor is added to BODY later,
        # these blocks stop pruning it.
        seeded = {entity["id"] for entity in BODY}
        if "body:oled" not in seeded:
            db.execute("DELETE FROM entities WHERE id='body:oled'")
            db.execute("DELETE FROM observations WHERE key LIKE 'body.oled%'")
            db.execute("UPDATE uncertainties SET status='resolved', resolved_at=?, evidence=? "
                       "WHERE status='open' AND lower(text) LIKE '%oled%'",
                       (now, "No display is attached to the body."))
        if "body:max30102" not in seeded:
            db.execute("DELETE FROM entities WHERE id='body:max30102'")
            db.execute("DELETE FROM observations WHERE key LIKE 'body.max30102%' "
                       "OR key LIKE 'body.optical%'")
            db.execute("UPDATE uncertainties SET status='resolved', resolved_at=?, evidence=? "
                       "WHERE status='open' AND lower(text) LIKE '%max30102%'",
                       (now, "No MAX30102 is attached to the body."))
        if "body:tmp117" not in seeded:
            db.execute("DELETE FROM observations WHERE key LIKE 'body.temperature_c%'")


def _iso(ts: float | None) -> str | None:
    if not ts:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _json_value(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


def _clip(value: Any, limit: int = 120) -> str:
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False)
    else:
        text = str(value)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit] + "…"


def observe(key: str, value: Any, *, source: str, confidence: float = 1.0,
            provenance: str = "direct", ttl: float = 60.0, note: str = "") -> dict[str, Any]:
    """Upsert the latest value for a key. TTL drives freshness at read time."""
    if provenance not in {"direct", "inferred"}:
        raise ValueError("provenance must be 'direct' or 'inferred'")
    confidence = max(0.0, min(1.0, float(confidence)))
    ttl = max(0.0, float(ttl))
    now = time.time()
    with LOCK, _db() as db:
        db.execute(
            "INSERT INTO observations(key, value_json, source, observed_at, confidence, provenance, ttl, note) "
            "VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, source=excluded.source, "
            "observed_at=excluded.observed_at, confidence=excluded.confidence, "
            "provenance=excluded.provenance, ttl=excluded.ttl, note=excluded.note",
            (key, _json_value(value), source, now, confidence, provenance, ttl, note[:200]),
        )
    return {"key": key, "value": value, "observed_at": now, "confidence": confidence,
            "provenance": provenance, "ttl": ttl}


def clear_observation(key: str, *, reason: str = "") -> bool:
    """Delete a derived observation so it cannot masquerade as current state.

    Used when a new camera frame supersedes an earlier scene description.
    """
    with LOCK, _db() as db:
        removed = db.execute("DELETE FROM observations WHERE key=?", (key,)).rowcount
    if removed:
        event("observation", "host:world", f"cleared {key}", {"reason": reason[:200]})
    return bool(removed)


def observation_value(key: str) -> Any:
    """Return the raw value of one observation, or None when absent."""
    with LOCK, _db() as db:
        row = db.execute("SELECT value_json FROM observations WHERE key=?", (key,)).fetchone()
    if not row:
        return None
    try:
        return json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return None


def upsert_device(address: str, *, bus: str = "i2c", name: str = "", status: str = "unknown",
                  confidence: float = 0.0, provenance: str = "inferred", library: str = "",
                  evidence: str = "", note: str = "") -> dict[str, Any]:
    """Record or refresh one discovered device profile.

    Presence (`status`) and identity (`identity`) are tracked separately. A weak
    observation (address-only candidate or unknown) must never overwrite a
    documented ID-register confirmation, and a scan that no longer sees the
    device marks it absent without erasing what was already confirmed.
    """
    if status not in {"confirmed", "candidate", "unknown", "absent"}:
        raise ValueError("invalid device status")
    if provenance not in {"direct", "inferred"}:
        raise ValueError("invalid device provenance")
    rank = {"": 0, "unknown": 1, "candidate": 2, "confirmed": 3}
    now = time.time()
    with LOCK, _db() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM devices WHERE address=?", (address,)).fetchone()
        first_seen = row["first_seen"] if row else now
        existing = dict(row) if row else {}
        existing_identity = existing.get("identity") or (
            existing.get("status") if existing.get("status") in rank else "")
        incoming_identity = status if status != "absent" else ""

        if status == "absent":
            # Presence is gone; keep the strongest identity and its evidence.
            final_identity = existing_identity
            final_status = "absent"
            fields = {key: existing.get(key, "") for key in
                      ("name", "confidence", "provenance", "library", "evidence", "note")}
            if final_identity:
                fields["note"] = "Previously identified; did not acknowledge the latest scan."
        elif rank.get(incoming_identity, 0) >= rank.get(existing_identity, 0):
            final_identity = incoming_identity
            final_status = incoming_identity or "unknown"
            fields = {"name": name, "confidence": confidence, "provenance": provenance,
                      "library": library, "evidence": evidence, "note": note}
        else:
            # Weaker evidence: keep the confirmed/candidate identity intact, but
            # record that the address still answered.
            final_identity = existing_identity
            final_status = existing_identity or "unknown"
            fields = {key: existing.get(key, "") for key in
                      ("name", "confidence", "provenance", "library", "evidence", "note")}

        db.execute(
            "INSERT INTO devices(address, bus, name, status, identity, confidence, provenance, "
            "library, evidence, note, first_seen, last_seen) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(address) DO UPDATE SET bus=excluded.bus, name=excluded.name, "
            "status=excluded.status, identity=excluded.identity, "
            "confidence=excluded.confidence, provenance=excluded.provenance, "
            "library=excluded.library, evidence=excluded.evidence, note=excluded.note, "
            "last_seen=excluded.last_seen",
            (address, bus, str(fields.get("name") or "")[:120], final_status, final_identity,
             max(0.0, min(1.0, float(fields.get("confidence") or 0.0))),
             fields.get("provenance") or "inferred", str(fields.get("library") or "")[:120],
             str(fields.get("evidence") or "")[:300], str(fields.get("note") or "")[:200],
             first_seen, now),
        )
    return device_profile(address) or {}


def device_profile(address: str) -> dict[str, Any] | None:
    with LOCK, _db() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM devices WHERE address=?", (address,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["age_seconds"] = round(time.time() - float(data["last_seen"]), 1)
    return data


def devices() -> list[dict[str, Any]]:
    with LOCK, _db() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM devices ORDER BY address").fetchall()
    now = time.time()
    return [{**dict(row), "age_seconds": round(now - float(row["last_seen"]), 1)}
            for row in rows]


def mark_devices_absent(present: set[str], *, bus: str = "i2c") -> list[str]:
    """Mark previously seen devices that did not answer the latest scan."""
    absent: list[str] = []
    for device in devices():
        if device["bus"] != bus or device["address"] in present or device["status"] == "absent":
            continue
        upsert_device(device["address"], bus=bus, name=device["name"], status="absent",
                      confidence=0.0, provenance="direct", library=device["library"],
                      evidence="Did not acknowledge the latest I2C scan.",
                      note="Previously seen; verify wiring before relying on it.")
        absent.append(device["address"])
    return absent


def event(kind: str, source: str, summary: str, data: Any = None) -> None:
    with LOCK, _db() as db:
        db.execute("INSERT INTO events(ts, kind, source, summary, data_json) VALUES(?,?,?,?,?)",
                   (time.time(), kind[:40], source[:80], summary[:300],
                    _json_value(data or {})))
        db.execute("DELETE FROM events WHERE id NOT IN "
                   "(SELECT id FROM events ORDER BY id DESC LIMIT ?)", (MAX_EVENTS,))


def set_entity(entity_id: str, status: str, *, label: str | None = None,
               metadata: dict[str, Any] | None = None) -> None:
    now = time.time()
    with LOCK, _db() as db:
        row = db.execute("SELECT status, label FROM entities WHERE id=?", (entity_id,)).fetchone()
        if row is None:
            db.execute("INSERT INTO entities(id, kind, label, status, last_seen, "
                       "capabilities_json, metadata_json) VALUES(?,?,?,?,?,?,?)",
                       (entity_id, "device", label or entity_id, status, now, "[]",
                        _json_value(metadata or {})))
            previous = None
        else:
            previous = row[0]
            db.execute("UPDATE entities SET status=?, last_seen=?, label=COALESCE(?, label), "
                       "metadata_json=? WHERE id=?",
                       (status, now, label, _json_value(metadata or {}), entity_id))
    if previous != status:
        event("entity", entity_id, f"{entity_id} status {previous or 'unknown'} -> {status}")


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", str(text).strip().lower())


def add_goal(text: str, source: str = "agent") -> dict[str, Any]:
    text = _clip(text, 200)
    now = time.time()
    with LOCK, _db() as db:
        existing = db.execute("SELECT id FROM goals WHERE lower(text)=? AND status='active'",
                              (_normalise(text),)).fetchone()
        if existing:
            return {"ok": True, "id": existing[0], "result": f"Goal already active: {text}"}
        cursor = db.execute("INSERT INTO goals(text, status, source, created_at, updated_at) "
                            "VALUES(?, 'active', ?, ?, ?)", (text, source[:40], now, now))
        goal_id = cursor.lastrowid
    event("goal", source, f"goal added: {text}")
    return {"ok": True, "id": goal_id, "result": f"Goal added: {text}"}


def update_goal(text: str, status: str) -> dict[str, Any]:
    if status not in {"active", "done", "blocked"}:
        return {"ok": False, "result": "status must be active, done, or blocked"}
    now = time.time()
    with LOCK, _db() as db:
        row = db.execute("SELECT id, text, status FROM goals WHERE lower(text)=? "
                         "ORDER BY id DESC LIMIT 1", (_normalise(text),)).fetchone()
        if row is None:
            row = db.execute("SELECT id, text, status FROM goals WHERE lower(text) LIKE ? "
                             "ORDER BY id DESC LIMIT 1", (f"%{_normalise(text)}%",)).fetchone()
        if row is None:
            return {"ok": False, "result": f"No goal matching: {text}"}
        db.execute("UPDATE goals SET status=?, updated_at=? WHERE id=?", (status, now, row[0]))
    event("goal", "agent", f"goal {row[1]}: {row[2]} -> {status}")
    return {"ok": True, "id": row[0], "result": f"Goal '{row[1]}' marked {status}."}


def add_uncertainty(text: str, evidence: str = "") -> dict[str, Any]:
    text = _clip(text, 200)
    evidence = _clip(evidence, 200)
    with LOCK, _db() as db:
        existing = db.execute("SELECT id FROM uncertainties WHERE lower(text)=? AND status='open'",
                              (_normalise(text),)).fetchone()
        if existing:
            return {"ok": True, "id": existing[0], "result": f"Uncertainty already open: {text}"}
        cursor = db.execute("INSERT INTO uncertainties(text, status, evidence, created_at) "
                            "VALUES(?, 'open', ?, ?)", (text, evidence, time.time()))
        uncertainty_id = cursor.lastrowid
    event("uncertainty", "agent", f"uncertainty added: {text}")
    return {"ok": True, "id": uncertainty_id, "result": f"Uncertainty recorded: {text}"}


def resolve_uncertainty(text: str, evidence: str = "") -> dict[str, Any]:
    now = time.time()
    with LOCK, _db() as db:
        row = db.execute("SELECT id, text FROM uncertainties WHERE status='open' AND "
                         "(lower(text)=? OR lower(text) LIKE ?) ORDER BY id DESC LIMIT 1",
                         (_normalise(text), f"%{_normalise(text)}%")).fetchone()
        if row is None:
            return {"ok": False, "result": f"No open uncertainty matching: {text}"}
        db.execute("UPDATE uncertainties SET status='resolved', resolved_at=?, evidence=? WHERE id=?",
                   (now, _clip(evidence, 200), row[0]))
    event("uncertainty", "agent", f"uncertainty resolved: {row[1]}")
    return {"ok": True, "id": row[0], "result": f"Uncertainty resolved: {row[1]}"}


def resolve_matching(pattern: str, evidence: str = "") -> int:
    """Resolve open uncertainties whose text matches a substring; returns count."""
    now = time.time()
    with LOCK, _db() as db:
        rows = db.execute("SELECT id, text FROM uncertainties WHERE status='open' AND "
                          "lower(text) LIKE ?", (f"%{pattern.lower()}%",)).fetchall()
        for uncertainty_id, _text in rows:
            db.execute("UPDATE uncertainties SET status='resolved', resolved_at=?, evidence=? "
                       "WHERE id=?", (now, _clip(evidence, 200), uncertainty_id))
    if rows:
        event("uncertainty", "host", f"resolved {len(rows)} uncertainty item(s) matching '{pattern}'")
    return len(rows)


def _observations(now: float) -> dict[str, dict[str, Any]]:
    with LOCK, _db() as db:
        rows = db.execute("SELECT key, value_json, source, observed_at, confidence, provenance, "
                          "ttl, note FROM observations ORDER BY key").fetchall()
    state: dict[str, dict[str, Any]] = {}
    for key, value_json, source, observed_at, confidence, provenance, ttl, note in rows:
        age = max(0.0, now - observed_at)
        fresh = True if ttl <= 0 else age <= ttl
        try:
            value = json.loads(value_json)
        except json.JSONDecodeError:
            value = value_json
        state[key] = {
            "value": value,
            "source": source,
            "timestamp": _iso(observed_at),
            "age_seconds": round(age, 1),
            "confidence": confidence,
            "provenance": provenance,
            "ttl_seconds": ttl,
            "fresh": fresh,
            "note": note,
        }
    return state


def _entities() -> list[dict[str, Any]]:
    now = time.time()
    with LOCK, _db() as db:
        rows = db.execute("SELECT id, kind, label, status, last_seen, capabilities_json, "
                          "metadata_json FROM entities ORDER BY id").fetchall()
    items = []
    for entity_id, kind, label, status, last_seen, caps_json, meta_json in rows:
        try:
            caps = json.loads(caps_json)
        except json.JSONDecodeError:
            caps = []
        try:
            metadata = json.loads(meta_json)
        except json.JSONDecodeError:
            metadata = {}
        items.append({
            "id": entity_id, "kind": kind, "label": label, "status": status,
            "last_seen": _iso(last_seen),
            "age_seconds": round(now - last_seen, 1) if last_seen else None,
            "capabilities": caps, "metadata": metadata,
        })
    return items


def _goals() -> list[dict[str, Any]]:
    with LOCK, _db() as db:
        rows = db.execute("SELECT id, text, status, source, created_at, updated_at "
                          "FROM goals ORDER BY CASE status WHEN 'active' THEN 0 ELSE 1 END, id DESC "
                          "LIMIT 20").fetchall()
    return [{"id": r[0], "text": r[1], "status": r[2], "source": r[3],
             "created_at": _iso(r[4]), "updated_at": _iso(r[5])} for r in rows]


def _uncertainties() -> list[dict[str, Any]]:
    with LOCK, _db() as db:
        rows = db.execute("SELECT id, text, status, evidence, created_at, resolved_at "
                          "FROM uncertainties ORDER BY CASE status WHEN 'open' THEN 0 ELSE 1 END, id DESC "
                          "LIMIT 20").fetchall()
    return [{"id": r[0], "text": r[1], "status": r[2], "evidence": r[3],
             "created_at": _iso(r[4]), "resolved_at": _iso(r[5])} for r in rows]


def _events(limit: int = 20) -> list[dict[str, Any]]:
    with LOCK, _db() as db:
        rows = db.execute("SELECT ts, kind, source, summary, data_json FROM events "
                          "ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)).fetchall()
    items = []
    for ts, kind, source, summary, data_json in rows:
        try:
            data = json.loads(data_json)
        except json.JSONDecodeError:
            data = {}
        items.append({"timestamp": _iso(ts), "kind": kind, "source": source,
                      "summary": summary, "data": data})
    return items


def _self_model() -> tuple[dict[str, Any], dict[str, Any]]:
    with LOCK, _db() as db:
        row = db.execute("SELECT identity_json, capabilities_json FROM self_model WHERE id=1").fetchone()
    if row is None:
        return IDENTITY, CAPABILITIES
    try:
        identity = json.loads(row[0])
    except json.JSONDecodeError:
        identity = IDENTITY
    try:
        capabilities = json.loads(row[1])
    except json.JSONDecodeError:
        capabilities = CAPABILITIES
    return identity, capabilities


def snapshot(include_events: bool = True) -> dict[str, Any]:
    now = time.time()
    identity, capabilities = _self_model()
    data: dict[str, Any] = {
        "generated_at": _iso(now),
        "identity": identity,
        "capabilities": capabilities,
        "body": _entities(),
        "state": _observations(now),
        "goals": _goals(),
        "uncertainty": _uncertainties(),
        "devices": devices(),
        "experience": experience.stats(),
        "lessons": experience.recent_failures(8),
    }
    if include_events:
        data["events"] = _events(20)
    return data


def format_for_prompt() -> str:
    """Compact, bounded rendering for the system prompt."""
    now = time.time()
    identity, capabilities = _self_model()
    entities = _entities()
    state = _observations(now)
    goals = [g for g in _goals() if g["status"] == "active"]
    uncertainty = [u for u in _uncertainties() if u["status"] == "open"]

    lines = ["SELF-MODEL (persistent, structured; observations are timestamped)"]
    lines.append(f"identity: {identity.get('name')} — {identity.get('purpose')}")
    lines.append("body:")
    for entity in entities:
        age = f"{entity['age_seconds']}s ago" if entity["age_seconds"] is not None else "never"
        caps = ",".join(entity.get("capabilities", [])[:6])
        lines.append(f"- {entity['id']} ({entity['label']}): {entity['status']}, last_seen {age}"
                     + (f", caps {caps}" if caps else ""))
    can = "; ".join(capabilities.get("can", [])[:4])
    cannot = "; ".join(capabilities.get("cannot", [])[:4])
    if can:
        lines.append(f"can: {can}")
    if cannot:
        lines.append(f"cannot: {cannot}")
    known = devices()
    if known:
        rendered = [f"{item['address']} {item['name'] or 'unidentified'} ({item['status']})"
                    for item in known[:8]]
        lines.append("devices: " + "; ".join(rendered))

    # A scene description is an interpretation of a *previous* frame, never
    # evidence of the current view. Keep it out of the fresh-state list so the
    # model does not repeat it when asked what it sees now.
    derived = {"eye.scene", "eye.scene_frame_id"}
    fresh = [(k, v) for k, v in state.items() if v["fresh"] and k not in derived]
    stale = [(k, v) for k, v in state.items() if not v["fresh"] and k not in derived]
    scene = state.get("eye.scene")
    if scene:
        frame_id = state.get("eye.scene_frame_id", {}).get("value")
        frame_text = f"frame {frame_id}, " if frame_id else ""
        lines.append(f"previous inferred scene ({frame_text}{scene['age_seconds']}s old; "
                     f"not the current view): {_clip(scene['value'], 140)}")
    if fresh:
        lines.append("state (fresh):")
        for key, item in fresh[:PROMPT_STATE_LIMIT]:
            lines.append(f"- {key}={_clip(item['value'], 80)} "
                         f"[{item['provenance']} {item['confidence']:.2f} {item['age_seconds']}s]")
    if stale:
        lines.append("stale (re-check before acting): "
                     + ", ".join(f"{k} ({v['age_seconds']}s)" for k, v in stale[:8]))
    if goals:
        lines.append("goals: " + "; ".join(f"[{g['status']}] {g['text'][:100]}" for g in goals[:5]))
    if uncertainty:
        lines.append("uncertainty: " + "; ".join(f"{u['text'][:100]}" for u in uncertainty[:5]))
    stats = experience.stats()
    lines.append(f"experience: {stats['records']} records, "
                 f"{stats['failure_patterns']} failure patterns")
    lines.append("rules: direct observations are evidence; inferred ones are hypotheses. "
                 "Re-check stale state. Never claim an unverified physical outcome.")
    return "\n".join(lines)[:2800]


def state_result() -> dict[str, Any]:
    return {"ok": True, "status": "ok", "result": format_for_prompt()}


def goal_result(text: str, action: str) -> dict[str, Any]:
    if action == "add":
        result = add_goal(text, source="agent")
    else:
        status = {"complete": "done", "block": "blocked"}.get(action, action)
        result = update_goal(text, status)
    return {**result, "status": "ok" if result.get("ok") else "error"}


def uncertainty_result(text: str, action: str, evidence: str = "") -> dict[str, Any]:
    result = add_uncertainty(text, evidence) if action == "add" else resolve_uncertainty(text, evidence)
    return {**result, "status": "ok" if result.get("ok") else "error"}


def ingest_tool_result(name: str, args: Any, result: dict[str, Any]) -> None:
    """Translate a tool result into observations, entity state, events, uncertainty."""
    outcome, error_class = experience.classify(result)
    detail = _clip(result.get("result") or result.get("error") or "", 200)
    event("tool", "host:tool", f"{name}: {outcome}" + (f" ({error_class})" if error_class != "none" else ""),
          {"tool": name, "arguments": experience._safe_args(args), "detail": detail})

    if outcome != "ok":
        if error_class in {"missing_hardware", "transport", "timeout"}:
            add_uncertainty(f"{name} failed: {detail[:120]}", evidence=detail[:200])
        if error_class in {"transport", "timeout"}:
            if name.startswith("camera"):
                set_entity("eye:s3cam", "unavailable")
            else:
                set_entity("body:devkit", "unavailable")
        return

    text = str(result.get("result") or "")
    source = "body:devkit"

    if name == "board_status":
        set_entity("body:devkit", "active")
        tools = result.get("tools")
        if isinstance(tools, list):
            observe("body.firmware_tools", [str(item) for item in tools], source=source,
                    confidence=1.0, ttl=3600)
        fields = dict(re.findall(r"(\w+)=([^,]+)", text))
        mapping = {
            "ESP32_IP": ("body.ip", 120, 1.0),
            "WiFi_RSSI_dBm": ("body.wifi_rssi_dbm", 120, 0.9),
            "free_heap_bytes": ("body.free_heap_bytes", 60, 1.0),
            "uptime_ms": ("body.uptime_ms", 30, 1.0),
            "firmware": ("body.firmware", 3600, 1.0),
        }
        for field, (key, ttl, conf) in mapping.items():
            if field in fields:
                value = fields[field].strip()
                if field in {"free_heap_bytes", "uptime_ms"}:
                    try:
                        value = int(value)
                    except ValueError:
                        pass
                observe(key, value, source=source, confidence=conf, ttl=ttl)
        for field, key in (("I2C_ready", "body.i2c_ready"), ("OTA_ready", "body.ota_ready"),
                           ("device_API_ready", "body.api_ready")):
            if field in fields:
                ready = fields[field].strip().lower() == "true"
                observe(key, ready, source=source, confidence=1.0, ttl=60)
                if field == "I2C_ready":
                    set_entity("body:i2c", "active" if ready else "unavailable")
        if "body:oled" in SEEDED_IDS and "OLED_SH1106_driver_ready" in fields:
            ready = fields["OLED_SH1106_driver_ready"].strip().lower() == "true"
            observe("body.oled_ready", ready, source=source, confidence=1.0, ttl=60)
            if ready:
                resolve_matching("oled", evidence="OLED driver reported ready")
        if "body:max30102" in SEEDED_IDS and "MAX30102_ready" in fields:
            ready = fields["MAX30102_ready"].strip().lower() == "true"
            observe("body.max30102_ready", ready, source=source, confidence=1.0, ttl=60)
            if ready:
                resolve_matching("max30102", evidence="MAX30102 reported ready")
        resolve_matching("device api request failed", evidence="board_status succeeded")

    elif name == "i2c_scan":
        set_entity("body:i2c", "active")
        found = 0
        present: set[str] = set()
        for line in text.splitlines():
            parsed = device_catalog.parse_scan_line(line)
            if not parsed:
                continue
            found += 1
            address, detail = parsed["address"], parsed["evidence"]
            present.add(address)
            if parsed["status"] == "unknown":
                add_uncertainty(f"Unknown I2C device at {address}; identity not established.",
                                evidence=detail[:160])
            upsert_device(
                address, bus="i2c", name=parsed["name"], status=parsed["status"],
                confidence=parsed["confidence"], provenance=parsed["provenance"],
                library=parsed["library"], evidence=detail,
                note="Confirmed by a documented ID register." if parsed["status"] == "confirmed"
                else "Candidate only; address alone is not an identity." if parsed["status"] == "candidate"
                else "Unregistered address; identity unknown.",
            )
            observe(f"body.i2c.{address}", detail, source=source,
                    confidence=parsed["confidence"], provenance=parsed["provenance"], ttl=300)
        absent = mark_devices_absent(present)
        observe("body.i2c.count", found, source=source, confidence=1.0, ttl=120)
        observe("body.i2c.absent", absent, source=source, confidence=1.0, ttl=120)
        if found:
            resolve_matching("i2c", evidence=f"{found} device(s) acknowledged")

    elif name in {"i2c_read_register", "i2c_dump"}:
        set_entity("body:i2c", "active")
        match = re.search(
            r"address=0x([0-9A-Fa-f]{2}), register=0x([0-9A-Fa-f]{2}), length=(\d+), "
            r"bytes=([0-9A-Fa-fx ]+)", text)
        if match:
            address = "0x" + match.group(1).upper()
            reading = {"register": "0x" + match.group(2).upper(),
                       "length": int(match.group(3)),
                       "bytes": match.group(4).strip()}
            observe(f"body.i2c.{address}.last_read", reading, source=source,
                    confidence=0.9, provenance="direct", ttl=300)
            device = device_profile(address)
            if device:
                upsert_device(address, bus=device["bus"], name=device["name"],
                              status=device["status"], confidence=device["confidence"],
                              provenance=device["provenance"], library=device["library"],
                              evidence=text[:300], note=device["note"])

    elif name == "lora_probe":
        set_entity("body:lora", "active")
        for pattern, key, ttl in ((r"version=(0x[0-9A-Fa-f]+)", "body.lora.version", 600),
                                  (r"modem=([^,]+)", "body.lora.modem", 600),
                                  (r"mode=([^,]+)", "body.lora.mode", 60),
                                  (r"frequency=([0-9.]+ MHz)", "body.lora.frequency", 600)):
            match = re.search(pattern, text)
            if match:
                observe(key, match.group(1).strip(), source=source, confidence=1.0, ttl=ttl)
        resolve_matching("lora", evidence="lora_probe succeeded")

    elif name == "tmp117_read":
        match = re.search(r"temperature_c=([-0-9.]+)", text)
        if match:
            observe("body.temperature_c", float(match.group(1)), source=source,
                    confidence=0.9, ttl=60)
        set_entity("body:i2c", "active")

    elif name == "max30102_read":
        match = re.search(r"latest_red=(\d+).*?latest_infrared=(\d+)", text)
        if match:
            observe("body.optical.raw_red", int(match.group(1)), source=source,
                    confidence=0.8, ttl=30)
            observe("body.optical.raw_infrared", int(match.group(2)), source=source,
                    confidence=0.8, ttl=30)

    elif name == "rgb_set_color":
        set_entity("body:rgb", "active")
        if isinstance(args, dict):
            state = {key: args.get(key) for key in ("red", "green", "blue", "brightness")}
            observe("body.rgb", state, source=source, confidence=0.9, ttl=60)
        resolve_matching("rgb", evidence="rgb_set_color succeeded")

    elif name in {"gpio_read", "gpio_write", "gpio_set_mode"}:
        pin = args.get("pin") if isinstance(args, dict) else None
        if isinstance(pin, int):
            value = args.get("value") if name == "gpio_write" else text
            observe(f"body.gpio.{pin}", value, source=source, confidence=0.9, ttl=30)

    elif name == "gpio_analog_read":
        pin = args.get("pin") if isinstance(args, dict) else None
        if isinstance(pin, int):
            observe(f"body.adc.{pin}", text, source=source, confidence=0.9, ttl=30)

    elif name == "camera_snapshot":
        set_entity("eye:s3cam", "active")
        # A new frame supersedes every earlier interpretation of the view.
        clear_observation("eye.scene", reason="new camera frame captured")
        clear_observation("eye.scene_frame_id", reason="new camera frame captured")
        meta = result.get("camera") or {}
        observe("eye.online", True, source="eye:s3cam", confidence=1.0, ttl=30)
        for key, ttl in (("ip", 300), ("resolution", 300), ("frame_id", 30)):
            if key in meta:
                observe(f"eye.{key}", meta[key], source="eye:s3cam", confidence=1.0, ttl=ttl)
        if "frame_bytes" in meta:
            observe("eye.frame_bytes", meta["frame_bytes"], source="eye:s3cam",
                    confidence=1.0, ttl=30)
        observe("eye.frame_at", _iso(time.time()), source="eye:s3cam",
                confidence=1.0, ttl=30)
        resolve_matching("eye", evidence="camera_snapshot succeeded")
        resolve_matching("camera", evidence="camera_snapshot succeeded")

    elif name == "camera_detect":
        set_entity("eye:s3cam", "active")
        detections = result.get("detections") or []
        observe("eye.detections", detections, source="vision-lab", confidence=0.7,
                provenance="inferred", ttl=30)
        if "detector_age_s" in result:
            observe("eye.detector_age_s", result["detector_age_s"], source="vision-lab",
                    confidence=1.0, ttl=30)


SCENE_BOILERPLATE = (
    "attached jpeg frame from eye:s3cam",
    "inspect the image and describe only what is visible",
    "the image is attached in the next message",
    "describe only what is visible in this image",
    "describe only what is visible in the newly attached frame",
    "start directly with what is visible",
    "do not say you will describe it",
    "do not mention these instructions",
    "do not mention tools",
    "do not repeat this instruction",
    "describe the visible content of the attached image",
    "captured a new frame from eye:s3cam",
    "was already captured this turn",
    "did not produce a usable description",
)

# Announcements and refusals are not scene descriptions. A reply that opens
# with one of these is talking about the process, not the picture.
SCENE_META = (
    "i will now describe",
    "i will describe",
    "let me describe",
    "my current view is",
    "the frame attached",
    "previous turn",
    "previous call",
    "i cannot see",
    "i can't see",
    "i don't see",
    "i do not see",
    "unable to see",
    "no image",
    "no new image",
    "image was not attached",
    "i do not have access",
    "i don't have access",
    "i do not have a new image",
    "i don't have a new image",
    "already captured",
    "will rely on",
    "based on the self-model",
    "cannot describe",
    "can't describe",
    "unable to describe",
    "the last frame observation",
)

# Words that a real visual description is very likely to contain. Used only as
# a fallback check when a meta phrase appears later in a long reply.
SCENE_VISUAL = (
    "visible", "appears", "shows", "image", "background", "foreground",
    "left", "right", "top", "bottom", "centre", "center", "light", "dark",
    "colour", "color", "wearing", "person", "people", "face", "hair", "hand",
    "object", "wall", "floor", "ceiling", "window", "door", "room", "table",
    "chair", "screen", "board", "wire", "device", "circuit", "component",
    "shirt", "jacket", "indoor", "outdoor", "blurred", "close-up",
)


def is_scene_description(text: str) -> bool:
    """Reject boilerplate, instruction echoes, and meta-only announcements."""
    text = (text or "").strip()
    if len(text) < 25:
        return False
    low = text.lower()
    if any(marker in low for marker in SCENE_BOILERPLATE):
        return False
    # Refusals and process talk usually appear in the opening sentence.
    if any(marker in low[:180] for marker in SCENE_META):
        return False
    # A long reply that still mentions meta terms must contain clear visual
    # content, otherwise it is an explanation rather than a description.
    if any(marker in low for marker in SCENE_META):
        return any(term in low for term in SCENE_VISUAL)
    return True


def record_scene(description: str, confidence: float = 0.6,
                 frame_id: str | None = None) -> bool:
    """Store a genuine scene description as an inferred observation."""
    if not is_scene_description(description):
        return False
    note = f"frame_id={frame_id}" if frame_id else ""
    observe("eye.scene", _clip(description, 400), source="gemma4:e4b",
            confidence=confidence, provenance="inferred", ttl=120, note=note)
    if frame_id:
        observe("eye.scene_frame_id", frame_id, source="eye:s3cam",
                confidence=1.0, ttl=120, note="frame described by eye.scene")
    event("perception", "eye:s3cam", "scene described",
          {"description": _clip(description, 200), "frame_id": frame_id})
    return True
