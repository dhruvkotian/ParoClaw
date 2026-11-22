#!/usr/bin/env python3
"""Check the correction loop still injects lessons alongside the world block."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="paroclaw-reflect-"))
os.environ["PAROCLAW_WORLD_DB"] = str(TMP / "world.sqlite3")
os.environ["PAROCLAW_EXPERIENCE_DB"] = str(TMP / "experience.sqlite3")
os.environ["PAROCLAW_DB"] = str(TMP / "sessions.sqlite3")
os.environ["PAROCLAW_REFLECT"] = "1"
sys.path.insert(0, str(HOST))

import app  # noqa: E402
import experience  # noqa: E402

FAILS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILS.append(name)


def main() -> int:
    app.init_db()
    experience.init()

    check("gpio 9 rejected", app.validate_tool_args("gpio_write", {"pin": 9, "value": 1}) is not None)
    check("gpio 5 allowed", app.validate_tool_args("gpio_write", {"pin": 5, "value": 1}) is None)
    check("camera_snapshot takes no args", app.validate_tool_args("camera_snapshot", {}) is None)
    check("set_goal validates action",
          app.validate_tool_args("set_goal", {"text": "x", "action": "nope"}) is not None)
    check("note_uncertainty validates action",
          app.validate_tool_args("note_uncertainty", {"text": "x", "action": "nope"}) is not None)

    local = app.call_device_tool("world_state", {})
    check("world_state local tool", local.get("ok") is True and "SELF-MODEL" in local["result"])
    goal = app.call_device_tool("set_goal", {"text": "verify RGB with the eye", "action": "add"})
    check("set_goal local tool", goal.get("ok") is True)
    note = app.call_device_tool("note_uncertainty",
                                {"text": "is the OLED lit", "action": "add", "evidence": "not checked"})
    check("note_uncertainty local tool", note.get("ok") is True)

    fake = '[{"tool": "gpio_write", "lesson": "GPIO9 is I2C; use an allowlisted pin such as 5."}]'
    original = app.llm.chat
    app.llm.chat = lambda messages, tools: {"role": "assistant", "content": fake}
    try:
        failure = {"ok": False, "status": "rejected",
                   "result": "Rejected by host policy: reserved pin"}
        experience.record("s", "gpio_write", {"pin": 9, "value": 1}, failure)
        app.reflect_on_turn([{"tool": "gpio_write", "arguments": {"pin": 9}, **failure}])
    finally:
        app.llm.chat = original

    found = experience.search("GPIO9", "gpio_write", 5)
    check("lesson stored", found.get("ok") is True and "GPIO9" in str(found.get("result")))

    prompt = app.system_prompt()
    check("prompt has world block", "SELF-MODEL" in prompt)
    check("prompt has goal", "verify RGB with the eye" in prompt)
    check("prompt has uncertainty", "is the OLED lit" in prompt)
    check("prompt has lesson", "GPIO9 is I2C" in prompt)

    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
