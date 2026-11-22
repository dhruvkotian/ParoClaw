#!/usr/bin/env python3
"""Camera freshness regression tests.

Covers the failure where an old eye.scene or the attachment boilerplate was
repeated instead of describing the newly captured frame.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="paroclaw-fresh-"))
os.environ["PAROCLAW_WORLD_DB"] = str(TMP / "world.sqlite3")
os.environ["PAROCLAW_EXPERIENCE_DB"] = str(TMP / "experience.sqlite3")
os.environ["PAROCLAW_DB"] = str(TMP / "sessions.sqlite3")
os.environ["PAROCLAW_CAMERA_TOKEN"] = "fresh-token"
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
        if self.headers.get("Authorization") != "Bearer fresh-token":
            self.send_response(401)
            self.end_headers()
            return
        if self.path == "/snapshot":
            body = b"\xff\xd8" + b"\x22" * 256 + b"\xff\xd9"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/status":
            body = json.dumps({"ok": True, "resolution": "320x240", "frame_count": 12}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


def start_eye() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Eye)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def install_fake_model(script):
    calls = {"n": 0}
    seen = {}

    def fake(messages, tools=None):
        calls["n"] += 1
        seen["last"] = list(messages)
        seen["tools"] = tools
        return script(calls["n"], messages, tools)

    original = app.call_model
    app.call_model = fake
    return calls, seen, original


def main() -> int:
    server, base = start_eye()
    camera.CAMERA_URL = base
    camera.VISION_URL = base
    camera.CAMERA_TOKEN = "fresh-token"
    app.init_db()

    # Scenario A: a stale scene must not survive a new frame or appear in the
    # next system prompt.
    world.observe("eye.scene", "OLD ELECTRONICS SCENE", source="test:stale",
                  confidence=0.99, provenance="inferred", ttl=600)
    world.observe("eye.scene_frame_id", "oldframe", source="test:stale",
                  confidence=1.0, provenance="direct", ttl=600)

    def script_a(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        return {"role": "assistant", "content": "A person wearing headphones in a room.",
                "tool_calls": []}

    calls, seen, original = install_fake_model(script_a)
    try:
        result = app.run_agent_turn("00000000-0000-0000-0000-0000000000a1", "take a snapshot")
    finally:
        app.call_model = original

    check("stale scene does not appear in refreshed prompt",
          "OLD ELECTRONICS SCENE" not in seen["last"][0]["content"])
    prompt_after = world.format_for_prompt()
    check("prompt labels previous scene as not current",
          "previous inferred scene" in prompt_after and "not the current view" in prompt_after)
    check("reply describes the new frame", "headphones" in result["reply"])

    state = world.snapshot(include_events=False)["state"]
    check("new scene stored", state.get("eye.scene", {}).get("value") ==
          "A person wearing headphones in a room.")
    check("new scene frame id stored", state.get("eye.scene_frame_id", {}).get("value") != "oldframe")
    check("scene frame id matches captured frame",
          state.get("eye.scene_frame_id", {}).get("value") ==
          result["events"][0].get("frame_id"))

    image_messages = [m for m in seen["last"] if m.get("role") == "user" and m.get("images")]
    check("image message is imperative", bool(image_messages) and
          "Describe only what is visible" in image_messages[0]["content"])
    check("image message names the new frame", bool(image_messages) and
          "New camera frame" in image_messages[0]["content"])

    # Scenario B: an echoed attachment instruction is not stored; one focused
    # retry produces the real description.
    def script_b(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        if n == 2:
            return {"role": "assistant",
                    "content": ("Attached JPEG frame from eye:s3cam, captured by camera_snapshot. "
                                "Inspect the image and describe only what is visible."),
                    "tool_calls": []}
        return {"role": "assistant", "content": "A person with dark hair faces the camera.",
                "tool_calls": []}

    calls_b, seen_b, original = install_fake_model(script_b)
    try:
        result_b = app.run_agent_turn("00000000-0000-0000-0000-0000000000b2", "what do you see")
    finally:
        app.call_model = original

    check("boilerplate is rejected", world.is_scene_description(
        "Attached JPEG frame from eye:s3cam, captured by camera_snapshot.") is False)
    check("retry replaces boilerplate", "dark hair" in result_b["reply"])
    check("retry used no tools", seen_b["tools"] == [])
    state_b = world.snapshot(include_events=False)["state"]
    check("boilerplate not stored as scene",
          "Attached JPEG" not in str(state_b.get("eye.scene", {}).get("value")))

    # Scenario C: two snapshot calls in one turn attach only one image.
    def script_c(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}},
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        return {"role": "assistant", "content": "A person with headphones.", "tool_calls": []}

    calls_c, seen_c, original = install_fake_model(script_c)
    try:
        result_c = app.run_agent_turn("00000000-0000-0000-0000-0000000000c3", "look twice")
    finally:
        app.call_model = original

    check("duplicate snapshot recorded", len(result_c["events"]) == 2 and
          result_c["events"][1].get("duplicate") is True)
    images = [m for m in seen_c["last"] if m.get("role") == "user" and m.get("images")]
    check("only one image attached", len(images) == 1)
    check("duplicate message does not say 'already captured'",
          "already captured" not in str(result_c["events"][1].get("result")).lower())
    check("duplicate message names the current frame",
          "current frame" in str(result_c["events"][1].get("result")).lower())
    check("capture tool removed after a frame is attached",
          "camera_snapshot" not in {item["function"]["name"] for item in (seen_c["tools"] or [])})

    # Scenario D: a meta announcement ("I will now describe it") is not a
    # description; retry once and store the real content.
    def script_d(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        if n == 2:
            return {"role": "assistant",
                    "content": ("My current view is the frame attached in the previous turn. "
                                "I will now describe it."),
                    "tool_calls": []}
        return {"role": "assistant", "content": "A person with dark hair sits in a chair.",
                "tool_calls": []}

    calls_d, seen_d, original = install_fake_model(script_d)
    try:
        result_d = app.run_agent_turn("00000000-0000-0000-0000-0000000000d4", "describe now")
    finally:
        app.call_model = original

    check("meta-only reply rejected", world.is_scene_description(
        "My current view is the frame attached in the previous turn. I will now describe it.") is False)
    check("meta reply retried", "dark hair" in result_d["reply"])
    state_d = world.snapshot(include_events=False)["state"]
    check("meta text not stored as scene",
          "previous turn" not in str(state_d.get("eye.scene", {}).get("value")))

    # Scenario E: a long refusal that mentions tools/timestamps is still meta.
    long_meta = ("I do not have a new image to describe as the previous call indicated a frame "
                 "was already captured. Based on the self-model, the last frame observation was "
                 "from 2026-11-16T18:01:18Z. If you want me to describe what I see now, I will "
                 "rely on the latest attached frame.")
    check("long meta refusal rejected", world.is_scene_description(long_meta) is False)

    def script_e(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        if n == 2:
            return {"role": "assistant", "content": long_meta, "tool_calls": []}
        return {"role": "assistant", "content": "A person with dark hair faces the camera.",
                "tool_calls": []}

    calls_e, seen_e, original = install_fake_model(script_e)
    try:
        result_e = app.run_agent_turn("00000000-0000-0000-0000-0000000000e5", "describe now")
    finally:
        app.call_model = original

    check("long meta reply retried", "dark hair" in result_e["reply"])
    check("retry after a capture uses no tools", seen_e["tools"] == [])

    # Scenario F: when the retry is also meta, return an honest fallback and do
    # not store the refusal as a scene.
    def script_f(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": "camera_snapshot", "arguments": {}}}]}
        return {"role": "assistant", "content": long_meta, "tool_calls": []}

    calls_f, seen_f, original = install_fake_model(script_f)
    try:
        result_f = app.run_agent_turn("00000000-0000-0000-0000-0000000000f6", "describe now")
    finally:
        app.call_model = original

    check("unusable retry returns the honest fallback",
          "did not produce a usable description" in result_f["reply"])
    state_f = world.snapshot(include_events=False)["state"]
    check("unusable retry is not stored as a scene",
          "last frame observation" not in str(state_f.get("eye.scene", {}).get("value")))

    # Scenario G: the model claims it took a snapshot but never calls the tool.
    # The host must capture anyway and discard the reused stale description.
    stale_reply = ("The image shows a close-up of electronic components on a circuit "
                   "board. There are some visible wires and components.")
    def script_g(n, messages, tools):
        if n == 1:
            return {"role": "assistant", "content": stale_reply, "tool_calls": []}
        return {"role": "assistant", "content": "A person with dark hair faces the camera.",
                "tool_calls": []}

    calls_g, seen_g, original = install_fake_model(script_g)
    try:
        result_g = app.run_agent_turn(
            "00000000-0000-0000-0000-0000000000g7",
            "can u access the eye and click a snap shot and tell me what can u see")
    finally:
        app.call_model = original

    check("camera intent forces a capture when the model skips the tool",
          any(event.get("tool") == "camera_snapshot" and event.get("ok")
              for event in result_g["events"]))
    check("stale reply is discarded after a forced capture",
          "electronic components" not in result_g["reply"])
    check("forced capture yields a real description", "dark hair" in result_g["reply"])
    state_g = world.snapshot(include_events=False)["state"]
    check("stale text is not stored as the scene",
          "electronic components" not in str(state_g.get("eye.scene", {}).get("value")))
    check("forced scene matches the captured frame",
          state_g.get("eye.scene_frame_id", {}).get("value") ==
          result_g["events"][0].get("frame_id"))

    # Scenario H: a non-camera question must not trigger a capture.
    def script_h(n, messages, tools):
        return {"role": "assistant", "content": "The board is idle at 24 C.", "tool_calls": []}

    calls_h, seen_h, original = install_fake_model(script_h)
    try:
        result_h = app.run_agent_turn("00000000-0000-0000-0000-0000000000h8",
                                      "what is the board temperature")
    finally:
        app.call_model = original

    check("non-camera question does not capture", result_h["events"] == [])
    check("non-camera reply is unchanged", result_h["reply"] == "The board is idle at 24 C.")

    server.shutdown()
    server.server_close()
    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
