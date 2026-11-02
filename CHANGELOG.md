# Changelog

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
