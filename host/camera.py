"""Hybrid eye client for the ParoClaw host.

Two independent paths:
  - direct: authenticated GET /snapshot from the Vision Lab camera firmware
  - detector: GET /api/state from the Vision Lab PC dashboard (YOLO11n)

The direct path always works when the eye is online. The detector path is an
enhancement that returns structured labels when the dashboard is running.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

CAMERA_URL = os.environ.get("PAROCLAW_CAMERA_URL", "http://192.168.0.181").rstrip("/")
CAMERA_TOKEN = os.environ.get("PAROCLAW_CAMERA_TOKEN", "")
VISION_URL = os.environ.get("PAROCLAW_VISION_URL", "http://127.0.0.1:8765").rstrip("/")
TIMEOUT = float(os.environ.get("PAROCLAW_CAMERA_TIMEOUT", "8"))
MAX_JPEG = int(os.environ.get("PAROCLAW_CAMERA_MAX_BYTES", "2000000"))
LOCK = threading.Lock()


def _iso(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts or time.time()))


def _fetch(url: str, token: str | None = None, timeout: float | None = None) -> bytes:
    headers = {"Accept": "image/jpeg, application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout or TIMEOUT) as response:
        return response.read()


def _camera_host() -> str:
    parsed = urllib.parse.urlsplit(CAMERA_URL)
    return parsed.hostname or CAMERA_URL


def status() -> dict[str, Any]:
    if not CAMERA_TOKEN:
        return {"ok": False, "status": "error",
                "result": "Camera token is not configured (PAROCLAW_CAMERA_TOKEN)."}
    try:
        body = _fetch(f"{CAMERA_URL}/status", CAMERA_TOKEN)
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": "error",
                "result": f"Eye status returned HTTP {exc.code}."}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "status": "error",
                "result": f"Eye unreachable at {CAMERA_URL}: {type(exc).__name__}."}
    except json.JSONDecodeError:
        return {"ok": False, "status": "error", "result": "Eye status was not JSON."}
    return {"ok": True, "status": "ok", "camera": payload,
            "result": f"Eye status: {json.dumps(payload, ensure_ascii=False)[:300]}"}


def snapshot() -> dict[str, Any]:
    """Capture one JPEG and return it for the model; no disk write."""
    if not CAMERA_TOKEN:
        return {"ok": False, "status": "error",
                "result": "Camera token is not configured (PAROCLAW_CAMERA_TOKEN)."}
    with LOCK:
        try:
            jpeg = _fetch(f"{CAMERA_URL}/snapshot", CAMERA_TOKEN)
        except urllib.error.HTTPError as exc:
            return {"ok": False, "status": "error",
                    "result": f"Eye snapshot returned HTTP {exc.code}."}
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return {"ok": False, "status": "error",
                    "result": f"Eye unreachable at {CAMERA_URL}: {type(exc).__name__}."}
        if not jpeg.startswith(b"\xff\xd8"):
            return {"ok": False, "status": "error",
                    "result": "Eye response was not a JPEG frame."}
        if len(jpeg) > MAX_JPEG:
            return {"ok": False, "status": "error",
                    "result": f"Eye frame is {len(jpeg)} bytes, above the {MAX_JPEG} byte cap."}
        frame_id = hashlib.sha256(jpeg).hexdigest()[:8]
        meta: dict[str, Any] = {"ip": _camera_host(), "frame_bytes": len(jpeg),
                                "frame_at": _iso(), "frame_id": frame_id}
        try:
            payload = json.loads(_fetch(f"{CAMERA_URL}/status", CAMERA_TOKEN).decode())
            meta["resolution"] = payload.get("resolution")
            meta["frame_count"] = payload.get("frame_count")
        except Exception:
            pass
    resolution = f", resolution {meta['resolution']}" if meta.get("resolution") else ""
    return {
        "ok": True,
        "status": "ok",
        "result": (f"Captured a new frame from eye:s3cam: frame_id={frame_id}, "
                   f"{len(jpeg)} bytes JPEG{resolution}, at {meta['frame_at']}."),
        "frame_id": frame_id,
        "image_b64": base64.b64encode(jpeg).decode("ascii"),
        "image_mime": "image/jpeg",
        "camera": meta,
    }


def detect() -> dict[str, Any]:
    """Read structured YOLO detections from the Vision Lab dashboard."""
    try:
        payload = json.loads(_fetch(f"{VISION_URL}/api/state", None, 5).decode())
    except urllib.error.HTTPError as exc:
        return {"ok": False, "status": "error",
                "result": f"Vision Lab returned HTTP {exc.code}."}
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"ok": False, "status": "error",
                "result": (f"Vision Lab dashboard is not reachable at {VISION_URL} "
                           f"({type(exc).__name__}). Start it on the host with "
                           f"./run.sh --camera {CAMERA_URL}.")}
    except json.JSONDecodeError:
        return {"ok": False, "status": "error", "result": "Vision Lab state was not JSON."}
    detections = payload.get("detections") or []
    if not isinstance(detections, list):
        detections = []
    detections = detections[:20]
    labels = ", ".join(f"{item.get('label')} {round(float(item.get('confidence', 0)) * 100)}%"
                       for item in detections if isinstance(item, dict))
    age = payload.get("age_seconds")
    summary = (f"YOLO detections ({payload.get('model', 'yolo')}, "
               f"{payload.get('inference_ms', 0)} ms, frame age {age}s): "
               + (labels if labels else "no COCO objects detected in the latest frame"))
    return {"ok": True, "status": "ok", "result": summary,
            "detections": detections, "detector_age_s": age,
            "model": payload.get("model"), "fps": payload.get("fps"),
            "last_error": payload.get("last_error")}
