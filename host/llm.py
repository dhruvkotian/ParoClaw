"""Provider-neutral chat + tool-calling adapter for the ParoClaw host.

Default behaviour is unchanged: local Ollama at OLLAMA_CHAT_URL. Setting
PAROCLAW_LLM_PROVIDER=openai routes the same tool loop through any
OpenAI-compatible /chat/completions endpoint: OpenRouter, Groq, Together,
Fireworks, vLLM, LM Studio, llama.cpp server, or the Cloudflare Worker gateway
in ../cloudflare/llm-gateway.

Design rules:
- The tool loop in app.py stays provider-agnostic; this module converts the
  Ollama-shaped transcript to and from the OpenAI shape.
- Remote requests are redacted by default: IPv4 addresses, MAC addresses and
  long hex tokens are replaced before the payload leaves the LAN. This is
  best-effort, not a guarantee. Tool *results* still contain device state, so
  run a remote provider only when that is acceptable.
- No secret is ever logged. Errors include the provider and HTTP status only.

Environment:
  PAROCLAW_LLM_PROVIDER=ollama|openai      (default: ollama)
  OLLAMA_CHAT_URL, OLLAMA_TAGS_URL, OLLAMA_MODEL   (local provider)
  PAROCLAW_LLM_BASE_URL=https://.../v1    (remote provider)
  PAROCLAW_LLM_API_KEY=...                (remote provider)
  PAROCLAW_LLM_MODEL=...                  (remote provider)
  PAROCLAW_LLM_TIMEOUT=180
  PAROCLAW_LLM_MAX_TOKENS=1024
  PAROCLAW_OLLAMA_NUM_CTX=8192            (local context window; camera turns need headroom)
  PAROCLAW_LLM_REDACT=1                   (default on for remote)
  PAROCLAW_LLM_HEADERS='{"HTTP-Referer":"https://example"}'  (optional)
  PAROCLAW_CLOUD_BLOCK_TOOLS=read_firmware_source,...        (optional)
  PAROCLAW_LLM_ALLOW_IMAGES=0             (remote camera frames stay local unless set to 1)
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any

PROVIDER = os.environ.get("PAROCLAW_LLM_PROVIDER", "ollama").strip().lower()
OLLAMA_URL = os.environ.get("OLLAMA_CHAT_URL", "http://127.0.0.1:11434/api/chat")
OLLAMA_TAGS_URL = os.environ.get("OLLAMA_TAGS_URL", "http://127.0.0.1:11434/api/tags")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:e4b")

BASE_URL = os.environ.get("PAROCLAW_LLM_BASE_URL", "").rstrip("/")
API_KEY = os.environ.get("PAROCLAW_LLM_API_KEY", "")
REMOTE_MODEL = os.environ.get("PAROCLAW_LLM_MODEL", "")
TIMEOUT = float(os.environ.get("PAROCLAW_LLM_TIMEOUT", "180"))
MAX_TOKENS = int(os.environ.get("PAROCLAW_LLM_MAX_TOKENS", "1024"))
# Ollama's default 4096-token window is too small for a camera turn: system
# prompt, 33 tool schemas, history and an image together exceed it.
NUM_CTX = int(os.environ.get("PAROCLAW_OLLAMA_NUM_CTX", "8192"))
REDACT = os.environ.get("PAROCLAW_LLM_REDACT", "1" if PROVIDER != "ollama" else "0") not in {"0", "false", "no"}
BLOCK_TOOLS = {name.strip() for name in os.environ.get("PAROCLAW_CLOUD_BLOCK_TOOLS", "").split(",") if name.strip()}
ALLOW_REMOTE_IMAGES = os.environ.get("PAROCLAW_LLM_ALLOW_IMAGES", "0") not in {"0", "false", "no"}
# Base64 image payloads must never be redacted: the hex pattern would corrupt them.
IMAGE_KEYS = {"images", "image_b64", "image_url", "image_mime"}

try:
    EXTRA_HEADERS = json.loads(os.environ.get("PAROCLAW_LLM_HEADERS", "{}"))
    if not isinstance(EXTRA_HEADERS, dict):
        EXTRA_HEADERS = {}
except json.JSONDecodeError:
    EXTRA_HEADERS = {}

_IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_MAC = re.compile(r"\b(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}\b")
_HEX_TOKEN = re.compile(r"\b[0-9A-Fa-f]{32,}\b")
_BEARER = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")


class LLMError(RuntimeError):
    """A provider error with no secret material in the message."""


def provider_name() -> str:
    return "ollama" if PROVIDER == "ollama" else "openai"


def model_name() -> str:
    return OLLAMA_MODEL if provider_name() == "ollama" else (REMOTE_MODEL or "remote-unset")


def is_local() -> bool:
    return provider_name() == "ollama"


def describe() -> str:
    if is_local():
        return f"ollama ({OLLAMA_URL}) model={OLLAMA_MODEL}"
    host = BASE_URL.split("://", 1)[-1].split("/", 1)[0] if BASE_URL else "unset"
    return f"openai-compatible ({host}) model={REMOTE_MODEL or 'unset'} redact={'on' if REDACT else 'off'}"


def _redact_text(value: str) -> str:
    value = _BEARER.sub("Bearer [redacted]", value)
    value = _MAC.sub("[mac]", value)
    value = _IPV4.sub("[ip]", value)
    value = _HEX_TOKEN.sub("[hex-token]", value)
    return value


def _redact(value: Any, key: str = "") -> Any:
    """Recursively redact string values before a remote request."""
    if key in IMAGE_KEYS:
        return value
    if isinstance(value, str):
        return _redact_text(value)
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, dict):
        return {name: _redact(item, name) for name, item in value.items()}
    return value


def _prepare(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for message in messages:
        item = dict(message)
        if item.get("role") == "tool" and item.get("tool_name") in BLOCK_TOOLS:
            item["content"] = "[tool result withheld by cloud policy]"
        if item.get("images") and not ALLOW_REMOTE_IMAGES:
            item.pop("images", None)
            item["content"] = (str(item.get("content") or "")
                               + " [image withheld: remote vision is disabled]").strip()
        prepared.append(item)
    return _redact(prepared) if REDACT else prepared


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read(400).decode("utf-8", errors="replace")
        raise LLMError(f"{provider_name()} returned HTTP {exc.code}: {detail[:300]}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LLMError(f"{provider_name()} request failed: {type(exc).__name__}") from None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        raise LLMError(f"{provider_name()} returned non-JSON content") from None


def health() -> bool:
    """Cheap reachability check; never raises and never includes the key."""
    try:
        if is_local():
            with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=3):
                return True
        if not BASE_URL:
            return False
        headers = {"Accept": "application/json"}
        if API_KEY:
            headers["Authorization"] = f"Bearer {API_KEY}"
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{BASE_URL}/models", headers=headers), timeout=4):
                return True
        except urllib.error.HTTPError:
            origin = BASE_URL.rsplit("/v1", 1)[0] if BASE_URL.endswith("/v1") else BASE_URL
            with urllib.request.urlopen(f"{origin}/health", timeout=4):
                return True
    except Exception:
        return False
    return False


def chat(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    """Return an Ollama-shaped assistant message: role/content/tool_calls."""
    if is_local():
        return _ollama_chat(messages, tools)
    return _openai_chat(_prepare(messages), tools)


def _ollama_chat(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "think": False,
        # Ollama's default output budget can stop longer answers early, and its
        # default context window is too small for image turns.
        "options": {"num_predict": MAX_TOKENS, "num_ctx": NUM_CTX},
        "messages": messages,
    }
    if tools:
        payload["tools"] = tools
    response = _post_json(OLLAMA_URL, payload, {"Content-Type": "application/json", "Accept": "application/json"}, TIMEOUT)
    message = response.get("message")
    if not isinstance(message, dict):
        raise LLMError("ollama response did not contain a message")
    return message


def _openai_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert the Ollama-style transcript to OpenAI chat/completions shape.

    Ollama uses tool_name on tool messages and object arguments on calls;
    OpenAI needs tool_call_id and a JSON-string arguments field. Call ids are
    generated deterministically here because the tool loop does not persist
    them.
    """
    converted: list[dict[str, Any]] = []
    pending: list[str] = []
    for index, message in enumerate(messages):
        role = message.get("role")
        if role == "assistant" and message.get("tool_calls"):
            calls = []
            ids = []
            for call_index, call in enumerate(message["tool_calls"]):
                function = call.get("function") or {}
                call_id = call.get("id") or f"call_{index}_{call_index}"
                arguments = function.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments or {})
                calls.append({"id": call_id, "type": "function",
                              "function": {"name": function.get("name", ""), "arguments": arguments}})
                ids.append(call_id)
            converted.append({"role": "assistant", "content": message.get("content") or "", "tool_calls": calls})
            pending = ids
        elif role == "tool":
            call_id = message.get("tool_call_id") or (pending.pop(0) if pending else "call_unknown")
            converted.append({"role": "tool", "tool_call_id": call_id,
                              "content": message.get("content") or ""})
        elif role == "user" and message.get("images"):
            mime = message.get("image_mime") or "image/jpeg"
            parts: list[dict[str, Any]] = [{"type": "text", "text": message.get("content") or ""}]
            for image in message["images"]:
                if not isinstance(image, str) or not image:
                    continue
                url = image if image.startswith("data:") else f"data:{mime};base64,{image}"
                parts.append({"type": "image_url", "image_url": {"url": url}})
            converted.append({"role": "user", "content": parts})
        else:
            converted.append({"role": role, "content": message.get("content") or ""})
    return converted


def _openai_chat(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    if not BASE_URL:
        raise LLMError("PAROCLAW_LLM_BASE_URL is required for the remote provider")
    if not REMOTE_MODEL:
        raise LLMError("PAROCLAW_LLM_MODEL is required for the remote provider")
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "User-Agent": "ParoClaw/0.2"}
    if API_KEY:
        headers["Authorization"] = f"Bearer {API_KEY}"
    for key, value in EXTRA_HEADERS.items():
        if isinstance(key, str) and isinstance(value, str):
            headers[key] = value
    payload = {
        "model": REMOTE_MODEL,
        "messages": _openai_messages(messages),
        "max_tokens": MAX_TOKENS,
        "stream": False,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    response = _post_json(f"{BASE_URL}/chat/completions", payload, headers, TIMEOUT)
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMError("remote provider returned no choices")
    message = choices[0].get("message") or {}
    normalized_calls = []
    for call in message.get("tool_calls") or []:
        function = call.get("function") or {}
        arguments = function.get("arguments")
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except json.JSONDecodeError:
                arguments = {}
        if not isinstance(arguments, dict):
            arguments = {}
        normalized_calls.append({"function": {"name": function.get("name", ""),
                                              "arguments": arguments}})
    return {"role": "assistant", "content": message.get("content") or "",
            "tool_calls": normalized_calls}
