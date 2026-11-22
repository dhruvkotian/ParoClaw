#!/usr/bin/env python3
"""Offline tests for the ParoClaw world model, camera client, and image messages."""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HOST = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="paroclaw-test-"))
os.environ["PAROCLAW_WORLD_DB"] = str(TMP / "world.sqlite3")
os.environ["PAROCLAW_EXPERIENCE_DB"] = str(TMP / "experience.sqlite3")
os.environ["PAROCLAW_CAMERA_TOKEN"] = "test-token-value"
sys.path.insert(0, str(HOST))

import camera  # noqa: E402
import experience  # noqa: E402
import llm  # noqa: E402
import world  # noqa: E402

FAILS: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(("PASS " if condition else "FAIL ") + name + (f" :: {detail}" if detail and not condition else ""))
    if not condition:
        FAILS.append(name)


def test_world() -> None:
    world.init()
    experience.init()

    snap = world.snapshot()
    check("identity name", snap["identity"]["name"] == "ParoClaw")
    check("capabilities present", bool(snap["capabilities"]["can"]) and bool(snap["capabilities"]["cannot"]))
    ids = {entity["id"] for entity in snap["body"]}
    check("body entities seeded", {"body:devkit", "body:i2c", "body:lora", "eye:s3cam"} <= ids, str(ids))

    world.observe("test.fresh", 42, source="unit", confidence=0.8, ttl=60)
    world.observe("test.stale", "old", source="unit", confidence=0.5, ttl=0.02,
                  provenance="inferred", note="short ttl")
    time.sleep(0.05)
    state = world.snapshot(include_events=False)["state"]
    fresh = state["test.fresh"]
    stale = state["test.stale"]
    check("observation has required fields",
          {"value", "source", "timestamp", "confidence", "provenance", "fresh"} <= set(fresh))
    check("fresh observation fresh", fresh["fresh"] is True and fresh["value"] == 42)
    check("stale observation stale", stale["fresh"] is False)
    check("provenance preserved", stale["provenance"] == "inferred")

    try:
        world.observe("bad", 1, source="unit", provenance="guess")
        check("invalid provenance rejected", False)
    except ValueError:
        check("invalid provenance rejected", True)

    world.set_entity("eye:s3cam", "active")
    entity = next(e for e in world.snapshot(include_events=False)["body"] if e["id"] == "eye:s3cam")
    check("entity status updates", entity["status"] == "active" and entity["last_seen"])
    kinds = [event["kind"] for event in world.snapshot()["events"]]
    check("entity event logged", "entity" in kinds)

    world.add_goal("test the eye")
    goals = world.snapshot(include_events=False)["goals"]
    check("goal added", any(g["text"] == "test the eye" and g["status"] == "active" for g in goals))
    world.update_goal("test the eye", "done")
    goals = world.snapshot(include_events=False)["goals"]
    check("goal completed", any(g["text"] == "test the eye" and g["status"] == "done" for g in goals))

    world.add_uncertainty("is the OLED visible", "not checked")
    unresolved = world.snapshot(include_events=False)["uncertainty"]
    check("uncertainty open", any(u["text"] == "is the OLED visible" and u["status"] == "open" for u in unresolved))
    world.resolve_uncertainty("is the OLED visible", "camera confirmed")
    unresolved = world.snapshot(include_events=False)["uncertainty"]
    check("uncertainty resolved",
          any(u["text"] == "is the OLED visible" and u["status"] == "resolved" for u in unresolved))

    prompt = world.format_for_prompt()
    check("prompt renders self-model", "SELF-MODEL" in prompt and "body:devkit" in prompt)
    check("prompt states evidence rule", "direct observations are evidence" in prompt)
    check("prompt is bounded", len(prompt) <= 2800)


def test_ingest() -> None:
    status = ("ESP32_IP=192.168.0.226, WiFi_RSSI_dBm=-55, free_heap_bytes=210000, "
              "uptime_ms=123456, firmware=paroclaw-2.3ds, I2C_ready=true, OTA_ready=true, "
              "device_API_ready=true, OLED_SH1106_driver_ready=true, MAX30102_ready=false")
    world.ingest_tool_result("board_status", {}, {"ok": True, "result": status})
    state = world.snapshot(include_events=False)["state"]
    check("board status ip observed", state.get("body.ip", {}).get("value") == "192.168.0.226")
    check("board status heap is int", state.get("body.free_heap_bytes", {}).get("value") == 210000)
    check("board status i2c entity", next(
        e for e in world.snapshot(include_events=False)["body"] if e["id"] == "body:i2c")["status"] == "active")
    check("absent sensor fields are ignored", "body.oled_ready" not in state
          and "body.max30102_ready" not in state)
    check("absent sensors are not body entities",
          all(e["id"] not in {"body:oled", "body:max30102"}
              for e in world.snapshot(include_events=False)["body"]))
    check("rgb entity seeded",
          any(e["id"] == "body:rgb" for e in world.snapshot(include_events=False)["body"]))

    scan = ("I2C scan on SDA=8, SCL=9 (7-bit addresses):\n"
            "- 0x48: TMP117 confirmed by ID register 0x0F=0x0117; suggested library: SparkFun TMP117\n"
            "- 0x53: candidate only (ADXL345); identity not confirmed\n"
            "- 0x77: unknown device acknowledged; no matching catalog entry\n")
    world.ingest_tool_result("i2c_scan", {}, {"ok": True, "result": scan})
    state = world.snapshot(include_events=False)["state"]
    check("verified i2c is direct", state["body.i2c.0x48"]["provenance"] == "direct"
          and state["body.i2c.0x48"]["confidence"] == 1.0)
    check("candidate i2c is inferred", state["body.i2c.0x53"]["provenance"] == "inferred"
          and state["body.i2c.0x53"]["confidence"] < 0.5)
    check("unknown i2c raises uncertainty",
          any("0x77" in u["text"] for u in world.snapshot(include_events=False)["uncertainty"]))

    world.ingest_tool_result("camera_snapshot", {}, {
        "ok": True, "result": "Eye frame captured",
        "camera": {"ip": "192.168.0.181", "resolution": "320x240", "frame_bytes": 3958},
    })
    state = world.snapshot(include_events=False)["state"]
    check("eye online observed", state.get("eye.online", {}).get("value") is True)
    check("eye resolution observed", state.get("eye.resolution", {}).get("value") == "320x240")
    check("eye source is eye", state.get("eye.online", {}).get("source") == "eye:s3cam")

    world.ingest_tool_result("camera_detect", {}, {
        "ok": True, "result": "YOLO detections", "detector_age_s": 0.4,
        "detections": [{"label": "person", "confidence": 0.91}],
    })
    state = world.snapshot(include_events=False)["state"]
    check("detections stored as inferred", state["eye.detections"]["provenance"] == "inferred")

    world.ingest_tool_result("board_status", {}, {"ok": False, "result": "Device API request failed: timeout"})
    check("transport failure marks body unavailable", next(
        e for e in world.snapshot(include_events=False)["body"] if e["id"] == "body:devkit")["status"] == "unavailable")

    world.record_scene("A red mug and a laptop on a desk.", confidence=0.7)
    state = world.snapshot(include_events=False)["state"]
    check("scene is inferred observation", state["eye.scene"]["provenance"] == "inferred"
          and "red mug" in str(state["eye.scene"]["value"]))
    experience.record("s", "gpio_write", {"pin": 9},
                      {"ok": False, "result": "Rejected by host policy: reserved pin"})
    experience.attach_lesson("gpio_write", "Use an allowlisted pin.")
    snap = world.snapshot()
    check("world exposes learned lessons", isinstance(snap.get("lessons"), list)
          and any(item.get("lesson") for item in snap["lessons"]))


class MockHandler(BaseHTTPRequestHandler):
    token = "test-token-value"
    mode = "ok"

    def log_message(self, *args) -> None:  # silence
        pass

    def _auth(self) -> bool:
        return self.headers.get("Authorization") == f"Bearer {self.token}"

    def do_GET(self) -> None:
        if self.mode == "error" and self.path != "/status":
            self.send_response(500)
            self.end_headers()
            return
        if self.path == "/status":
            if not self._auth():
                self.send_response(401)
                self.end_headers()
                return
            body = json.dumps({"ok": True, "device": "vision-lab-camera", "ip": "127.0.0.1",
                               "wifi": True, "frame_count": 3, "resolution": "320x240"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/snapshot":
            if not self._auth():
                self.send_response(401)
                self.end_headers()
                return
            body = b"\xff\xd8" + b"\x00" * 64 + b"\xff\xd9"
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == "/api/state":
            body = json.dumps({"device": "vision-lab-camera", "model": "yolo11n.pt",
                               "inference_ms": 12.5, "fps": 8.1, "age_seconds": 0.3,
                               "detections": [{"label": "cup", "confidence": 0.77}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_response(404)
        self.end_headers()


def test_camera() -> None:
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    camera.CAMERA_URL = f"http://127.0.0.1:{port}"
    camera.VISION_URL = f"http://127.0.0.1:{port}"
    camera.CAMERA_TOKEN = "test-token-value"
    try:
        status = camera.status()
        check("camera status ok", status["ok"] and status["camera"]["resolution"] == "320x240")

        shot = camera.snapshot()
        check("camera snapshot ok", shot["ok"] and shot.get("image_mime") == "image/jpeg")
        check("camera snapshot base64 decodes to jpeg",
              base64.b64decode(shot["image_b64"]).startswith(b"\xff\xd8"))
        check("camera snapshot no disk path", "path" not in shot and "file" not in shot)
        check("camera snapshot reports bytes", shot["camera"]["frame_bytes"] == 68)

        detected = camera.detect()
        check("camera detect ok", detected["ok"] and detected["detections"][0]["label"] == "cup")
        check("camera detect summary", "cup" in detected["result"])

        camera.CAMERA_TOKEN = ""
        missing = camera.snapshot()
        check("camera without token errors", not missing["ok"] and "token" in missing["result"].lower())

        camera.CAMERA_TOKEN = "wrong"
        unauthorized = camera.status()
        check("camera rejects wrong token", not unauthorized["ok"] and "401" in unauthorized["result"])

        camera.CAMERA_TOKEN = "test-token-value"
        camera.VISION_URL = "http://127.0.0.1:1"
        unreachable = camera.detect()
        check("camera detect explains dashboard", not unreachable["ok"] and "Vision Lab" in unreachable["result"])
    finally:
        server.shutdown()
        server.server_close()


def test_llm_images() -> None:
    image = base64.b64encode(b"\xff\xd8" + b"ABCDEF" * 40).decode()

    llm.PROVIDER = "openai"
    llm.REDACT = True
    llm.ALLOW_REMOTE_IMAGES = False
    prepared = llm._prepare([{"role": "user", "content": "look", "images": [image]}])
    check("remote images withheld by default",
          "images" not in prepared[0] and "withheld" in prepared[0]["content"])

    llm.ALLOW_REMOTE_IMAGES = True
    prepared = llm._prepare([{"role": "user", "content": "look", "images": [image]}])
    check("remote images kept when enabled", prepared[0]["images"] == [image])
    check("image payload not redacted", prepared[0]["images"][0] == image)

    converted = llm._openai_messages(prepared)
    parts = converted[0]["content"]
    check("openai image becomes content parts", isinstance(parts, list) and len(parts) == 2)
    check("openai image data url", parts[1]["image_url"]["url"] == f"data:image/jpeg;base64,{image}")

    llm.REDACT = False
    transcript = [
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"function": {"name": "board_status", "arguments": {}}}]},
        {"role": "tool", "tool_name": "board_status", "content": "ok"},
    ]
    converted = llm._openai_messages(transcript)
    check("tool transcript still converts", converted[1]["tool_calls"][0]["function"]["name"] == "board_status"
          and converted[2]["role"] == "tool" and converted[2]["tool_call_id"].startswith("call_"))

    captured: dict = {}
    original = llm._ollama_chat

    def fake_ollama(messages, tools):
        captured["messages"] = messages
        return {"role": "assistant", "content": "done", "tool_calls": []}

    llm._ollama_chat = fake_ollama
    try:
        llm.PROVIDER = "ollama"
        llm.chat([{"role": "user", "content": "look", "images": [image]}], [])
        check("local provider keeps raw image", captured["messages"][0]["images"] == [image])
    finally:
        llm._ollama_chat = original


def main() -> int:
    test_world()
    test_ingest()
    test_camera()
    test_llm_images()
    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    raise SystemExit(main())
