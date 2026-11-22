#!/usr/bin/env python3
"""End-to-end turn test: camera tool -> image message -> world state, no base64 leak."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="paroclaw-turn-"))
os.environ["PAROCLAW_WORLD_DB"] = str(TMP / "world.sqlite3")
os.environ["PAROCLAW_EXPERIENCE_DB"] = str(TMP / "experience.sqlite3")
os.environ["PAROCLAW_DB"] = str(TMP / "sessions.sqlite3")
os.environ["PAROCLAW_CAMERA_TOKEN"] = "turn-token"
os.environ["PAROCLAW_REFLECT"] = "0"
sys.path.insert(0, str(HOST))

import app  # noqa: E402
import camera  # noqa: E402
import world  # noqa: E402

FAILS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILS.append(name)


class Eye(BaseHTTPRequestHandler):
    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        if self.headers.get("Authorization") != "Bearer turn-token":
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/snapshot":
            body = b"\xff\xd8" + b"\x11" * 128 + b"\xff\xd9"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/status":
            body = json.dumps({"ok": True, "resolution": "320x240", "frame_count": 9}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Eye)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    camera.CAMERA_URL = base
    camera.VISION_URL = base
    camera.CAMERA_TOKEN = "turn-token"
    app.init_db()

    seen: dict = {}
    calls = {"n": 0}

    def fake_model(messages, tools=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        seen["messages"] = list(messages)
        return {"role": "assistant", "content": "I see a desk with a red mug.", "tool_calls": []}

    original = app.call_model
    app.call_model = fake_model
    try:
        result = app.run_agent_turn("00000000-0000-0000-0000-000000000001", "look around")
    finally:
        app.call_model = original
        server.shutdown()
        server.server_close()

    check("turn returned reply", "red mug" in result["reply"])
    check("one tool event", len(result["events"]) == 1 and result["events"][0]["tool"] == "camera_snapshot")
    check("event ok", result["events"][0].get("ok") is True)
    check("event has frame id", len(str(result["events"][0].get("frame_id", ""))) == 8)
    check("result names the new frame", "Captured a new frame" in str(result["events"][0].get("result")))
    check("result avoids echoable attachment wording",
          "image is attached" not in str(result["events"][0].get("result")).lower())
    check("base64 not in event", "image_b64" not in result["events"][0])
    check("event is JSON serializable", bool(json.dumps(result["events"])))

    sent = seen.get("messages") or []
    image_messages = [m for m in sent if m.get("role") == "user" and m.get("images")]
    check("image attached as user message", len(image_messages) == 1)
    check("image is jpeg base64", bool(image_messages) and
          __import__("base64").b64decode(image_messages[0]["images"][0]).startswith(b"\xff\xd8"))
    check("image hint mentions eye", image_messages and "eye:s3cam" in image_messages[0]["content"])
    tool_messages = [m for m in sent if m.get("role") == "tool"]
    check("tool message has text only", tool_messages and "image_b64" not in json.dumps(tool_messages))

    state = world.snapshot(include_events=False)["state"]
    check("world eye online", state.get("eye.online", {}).get("value") is True)
    check("world task observed", "host.task" in state)
    check("world scene recorded", "eye.scene" in state and "mug" in str(state["eye.scene"]["value"]))
    check("scene inferred", state["eye.scene"]["provenance"] == "inferred")

    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
