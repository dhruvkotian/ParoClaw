# Changelog

## 0.3.1 - 2026-11-29

- Added `src/ParoclawLocalBackend.h`, an optional adapter from ParoClaw to the
  ESP32-S3 LLM Runtime. It uses only `llm::Backend`, is guarded by
  `__has_include(<LlmBackend.h>)`, and provides a blocking `complete()` that
  cancels and waits on a wait timeout so the stack sink is never left behind.
  Prompt formatting, tool parsing and memory stay in ParoClaw. See
  `docs/LOCAL-BACKEND.md`.
- The adapter requires ESP32-S3 LLM Runtime v0.6.1 or later. v0.6.0 can accept
  a serving request and never finish it; the v0.6.1 release fixes that worker
  hang and the queue depth accounting.

## 0.3.0 - 2026-11-22

- Added the LAN host app in `host/`: browser UI, Ollama/OpenAI-compatible tool-calling loop, SQLite chat sessions, and authenticated device API client. Standard library only; no pip packages.
- Added a persistent self-model and world state in SQLite: identity, purpose, body entities, capabilities, goals, open uncertainty, timestamped observations with provenance and freshness, and an append-only event log. Exposed through the `world_state` tool and `GET /api/world`.
- Added experience memory and self-correction: every tool outcome is recorded, failed turns distil short lessons, recurring failures and a working example are fed back into later prompts, and `recall_experience` exposes the history.
- Added device discovery: `i2c_scan` stores confirmed, candidate, and unknown profiles; `identify_device` confirms an identity only when a documented ID register matches; `device_inventory`, read-only `i2c_read_register`, and bounded `i2c_dump` support inspection.
- Added read-only `lora_probe` for SX127x/Ra-02 modules. It reads version, modem, mode, and frequency over SPI and never transmits.
- Added Eye support: `camera_snapshot` captures one authenticated JPEG from the ESP32-S3-CAM for direct model inspection, and `camera_detect` reads YOLO labels from the Vision Lab dashboard. Capture-on-request only; no recording or streaming.
- Added approval-gated registry, firmware-edit, build, and OTA workflows. Builds never flash; OTA requires a separate human approval and reports upload, reboot, and health-check progress.
- Added the optional Cloudflare Worker gateway for OpenAI-compatible remote inference.
- Added `docs/ARCHITECTURE.md` covering topology, file map, turn loop, self-model, tool catalog, hardware discovery, safety model, and positioning.
- Added offline host tests for discovery, reflection, world state, camera freshness, and camera turns.
- Documented current boundaries: one OTA target per host instance, no automatic board-profile detection, USB first-flash for blank boards, and LAN-only camera frames by default.

## 0.2.1 - 2026-11-02

- Added Arduino Library Manager-compatible layout and public `paroclaw.h` API.
- Moved Wi-Fi/Ollama credentials into the caller-provided `ParoclawConfig`; no private `config.h` is required inside the library.
- Kept the v0.1.1/v0.2 LittleFS paths and JSONL event format for existing log compatibility.
- Added deterministic final-response fallback when Gemma returns empty content after the ESP32 has already executed hardware tool(s). The fallback reports tool results and does not re-run hardware commands.
- Kept GPIO read-mode distinctions, PWM detach behavior, bounded RGB timing sequence, and direct-hardware-request guard from v0.2.

## 0.2.0 - 2026-11-02

- Renamed the project from EmbodiedS3 to Paroclaw.
- Added the bounded `rgb_off_then_set` tool.
- Added GPIO mode-aware digital read behavior and safer ADC/PWM transitions.
- Added a firmware-side retry/fail-closed guard for direct live hardware requests.
