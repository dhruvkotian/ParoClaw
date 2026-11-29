# ParoClaw

[![DOI](https://zenodo.org/badge/DOI/10.5281/zenodo.24442025.svg)](https://doi.org/10.5281/zenodo.24442025)

**ParoClaw** is a local-first AI agent system for ESP32-S3 boards. It combines firmware-side hardware tools with a LAN browser app that talks to a local Ollama model and the authenticated device API. The Arduino library and the standalone host-managed firmware are related project components; see the matching workflow docs before building or flashing.

In the embodied setup the DevKit is the **body** (actuators, GPIO, radio), the ESP32-S3-CAM running Vision Lab firmware is the **eye**, and the LAN host is the **nervous system** (LLM, world model, detector, approvals).

> **Development release:** 0.3.1. Tested by the project maintainer on an ESP32-S3 with Arduino-ESP32 core 3.x and Ollama/Gemma 4. The Arduino library example compiles with Arduino CLI for `esp32:esp32:esp32s3` (core 3.3.12); still compile and test against your exact board and partition scheme before deploying to hardware.

## What it does

### System feature summary

- **Local AI chat:** browser UI, Ollama tool-calling loop, and SQLite-backed chat sessions on the LAN host.
- **ESP32 device controls:** authenticated status and bounded tools for the onboard RGB, allowlisted GPIO/ADC/PWM, I²C discovery, and a read-only Ra-02/SX127x LoRa probe. The current body has **no I²C sensors or display attached**; sensor/display tools report missing hardware rather than inventing readings.
- **I²C identity catalog:** scans addresses but reports a device only when a documented ID register matches; address-only parts are candidates, not identities. Each match includes a suggested Arduino library, which the model can then pin and propose for approval.
- **Read-only LoRa probe:** `lora_probe` (and the `/lora` serial command) reads an SX127x/Ra-02 module's version, modem, mode and frequency over SPI. It never transmits. A Ra-02 is SPI, not I²C, so `i2c_scan` will not detect it.
- **Experience memory:** the host records every tool outcome, distils short lessons after failed turns, and feeds recurring failures plus a working example back into later prompts. `recall_experience` lets the agent inspect its own history. This is the learn-from-mistakes loop, not a health feature.
- **Self-model and world state:** a persistent SQLite representation of identity, purpose, body entities and status, capabilities, goals, open uncertainty, and an append-only event log. Every observation carries its source, timestamp, confidence, direct-vs-inferred provenance, and TTL-based freshness. The agent can read it with `world_state` and expose it at `GET /api/world`.
- **Eye (Vision Lab):** `camera_snapshot` captures one authenticated 320×240 JPEG from the ESP32-S3-CAM and attaches it to the model for direct inspection; `camera_detect` reads YOLO labels when the Vision Lab dashboard is running. Capture-on-request only, no recording or streaming.
- **Local or remote inference:** the same tool loop runs against local Ollama or any OpenAI-compatible endpoint, optionally through the included Cloudflare Worker gateway.
- **Persistent device memory:** LittleFS event logs with recent-entry and keyword-search tools.
- **Firmware workflow:** fixed build profiles for the 4 MB ESP32-S3 SuperMini and 16 MB flash / 8 MB PSRAM N16/R8 DevKit.
- **Approval-gated development:** Arduino Registry installs, single-file firmware edit proposals, and OTA deployments require explicit review/approval. Compiling alone never flashes.
- **OTA visibility:** approval UI reports upload progress and reboot/health-check stages; the host checks authenticated device status after upload.
- **Local USB workflow:** [`../firmware-flash/`](../firmware-flash/README.md) has separate profile sketches, private config copies, build checks, and confirmation-gated USB flash commands.

Firmware-side behavior also includes a guard for direct live hardware requests that receive no hardware tool call and a final-response fallback that reports a completed tool result without repeating the hardware action.

The ESP32 executes the tools. The model does not execute arbitrary C++ and cannot upload firmware or change network credentials through the exposed tools.

## Hardware and software target

Current release target:

- ESP32-S3 development board.
- Arduino-ESP32 core 3.x (LEDC API used by this firmware).
- Board with an onboard WS2812/NeoPixel connected to GPIO48, as used during development. Change and verify the RGB pin for other boards before use.
- A Ra-02 / SX1278 LoRa module on SPI for the read-only `lora_probe`. It is 3.3 V only and needs an antenna before any transmit-capable code.
- No I²C sensors and no display are attached in the current build. The I²C bus is still exposed for discovery, but TMP117/MAX30102/OLED tools report missing hardware.
- A LittleFS-capable partition scheme. The firmware mounts LittleFS with `LittleFS.begin(false)` and never automatically formats the partition.
- A computer/server running Ollama, reachable from the ESP32 over the same LAN.

Dependencies managed by Library Manager:

- ArduinoJson
- Adafruit NeoPixel

WiFi, HTTPClient and LittleFS are supplied by the ESP32 Arduino core.

## Install

### Arduino IDE

1. Install Espressif's `esp32` board platform and select your exact ESP32-S3 board.
2. Install **Paroclaw** through Library Manager when the registry listing is available, or use **Sketch → Include Library → Add .ZIP Library…** with this repository's ZIP archive for pre-registry installation.
3. Install the dependencies **ArduinoJson** and **Adafruit NeoPixel** if the IDE does not install them automatically.
4. Open **File → Examples → Paroclaw → ESP32S3_LocalAgent**.
5. Replace the Wi-Fi and Ollama placeholders in the example with your own values.
6. Keep the flash size, PSRAM, partition scheme and other board settings appropriate for your board. Select a partition scheme with LittleFS/data storage.
7. Ensure **Erase All Flash Before Sketch Upload** is disabled if preserving an existing LittleFS filesystem.
8. Compile and upload, then open Serial Monitor at 115200 baud.

### Arduino Library Manager

The library is laid out using Arduino's `src/`, `examples/` and root `library.properties` format. To register it, the maintainer must publish a compliant tagged release and submit the repository URL to the Arduino Library Registry. Registry acceptance is not automatic; its bot checks the tagged release for compliance.

## Minimal sketch

```cpp
#include <ParoClaw.h>

static const char WIFI_SSID[] = "YOUR_WIFI_SSID";
static const char WIFI_PASSWORD[] = "YOUR_WIFI_PASSWORD";
static const char OLLAMA_URL[] = "http://YOUR_OLLAMA_HOST:11434/api/chat";
static const char MODEL_NAME[] = "gemma4:e4b";

Paroclaw agent;

void setup() {
  ParoclawConfig config;
  config.wifiSsid = WIFI_SSID;
  config.wifiPassword = WIFI_PASSWORD;
  config.ollamaUrl = OLLAMA_URL;
  config.modelName = MODEL_NAME;
  agent.begin(config);
}

void loop() {
  agent.loop();
}
```

`begin()` starts Serial at 115200. It returns `true` when Wi-Fi connects. Continue calling `agent.loop()` even if Wi-Fi is unavailable; local serial memory commands remain available.

## Optional local inference backend

With the ESP32-S3 LLM Runtime installed, `src/ParoclawLocalBackend.h` adapts an `llm::Backend` into a blocking completion call. It is optional: the include is guarded, so ParoClaw builds without the runtime. The adapter uses only the runtime's backend contract and keeps prompt formatting, tool parsing and memory in ParoClaw. See [`docs/LOCAL-BACKEND.md`](docs/LOCAL-BACKEND.md) for wiring, ownership and the current limits.

## Supported serial commands

- `/help`
- `/clear` — clear RAM conversation context only.
- `/history` — display the RAM conversation history.
- `/logs` — display recent persistent event-log entries.
- `/find <word>` — search persistent event records.
- `/memstats` — report LittleFS usage and retention bounds.
- `/clearlogs CONFIRM` — delete Paroclaw log files.
- `/formatfs CONFIRM` — format the entire mounted LittleFS partition. **Destructive.**

Do not run `/formatfs CONFIRM` or `/clearlogs CONFIRM` during an upgrade unless you intentionally want to erase the associated data.

## Persistent memory compatibility

The library keeps the existing paths and JSONL record fields used by the v0.1.1/v0.2 standalone firmware:

- `/agent_log.jsonl`
- `/agent_log_old.jsonl`

It uses `LittleFS.begin(false)`, so a mount failure does not trigger an automatic format. A firmware upload can still erase flash if the upload/board settings explicitly request a full-chip erase; leave that option disabled when preserving data.

## Hardware safety notes

- The tool layer allowlists GPIO pins; the allowlist is conservative but must still be checked against the exact board schematic.
- GPIO48 is reserved for the onboard NeoPixel in the development configuration.
- GPIO readback while configured as output is explicitly described as output readback, not an external input measurement.
- PWM pins must be reconfigured before digital/ADC measurements.
- Unconnected digital and analog inputs can float. Use a defined electrical level or a suitable pull resistor.
- Never apply 5 V to ESP32-S3 GPIO pins. Use 3.3 V logic.
- Do not connect motors, relays, servos or other high-current loads directly to GPIO pins. Use suitable driver circuitry and independent power management.
- Tool results are firmware-reported operations/measurements. They are not independent physical verification of external wiring or the behavior of attached devices.

## Architecture

See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the full system architecture — topology, file map, turn loop, self-model, tool catalog, hardware discovery pipeline, safety model, and positioning. [`extras/docs/architecture.md`](extras/docs/architecture.md) is the older serial-only flow, and [`extras/docs/validation.md`](extras/docs/validation.md) covers release validation.

### Embodied agent loop

The host runs a closed loop rather than a stateless chat:

1. **Perceive:** `board_status`, `i2c_scan`, sensor reads when hardware is present, `camera_snapshot`, and `camera_detect` produce observations with source, timestamp, confidence, provenance, and freshness.
2. **Identify:** I²C devices are named only when a documented ID register matches; address-only hits remain candidates and open uncertainty. The current bus is empty.
3. **Act:** allowlisted GPIO/ADC/PWM, the onboard RGB, and memory operations go through the device API.
4. **Verify:** read-back tools confirm electronic outcomes; the eye confirms physical ones (colour, pixels) that have no electronic read-back.
5. **Learn:** every outcome is stored; failures produce lessons; the self-model keeps goals, uncertainty, and an event history across turns.

The eye is the existing Vision Lab camera firmware and stays a separate board. It is not merged into the DevKit firmware because the camera pins collide with the body's I²C and LoRa wiring.

## LAN host app and firmware workflows

The browser app, host setup, approval workflow, supported tools, and OTA procedure are documented in [`host/README.md`](host/README.md). Laptop-local USB build/flash instructions are in [`../firmware-flash/README.md`](../firmware-flash/README.md). Keep `config.h`, `.env`, tokens, and passwords private; never paste them into issues or commit them.

### Current boundaries

- A single running host instance has one configured OTA target at a time; separate browser tabs share that setting. Multi-device management requires separately isolated host instances and is not yet packaged as a supported setup.
- The host does not auto-detect physical board flash/PSRAM profiles. Verify the target and profile before approving an OTA.
- A new or blank board must first be flashed over USB with Wi-Fi and OTA configured.
- Hardware results are firmware-reported and may not independently verify external wiring or physical output. Sensor values have the limits described in the hardware safety notes below.
- The eye is optional. When it is offline, camera tools report an error and the self-model marks `eye:s3cam` unavailable; the body tools keep working.
- Camera frames stay on the LAN. A remote inference provider withholds images unless `PAROCLAW_LLM_ALLOW_IMAGES=1`.

## Versioning

This library package is versioned independently from the earlier standalone sketch. The 0.3.0 release adds the LAN host app, self-model and world state, experience memory, device discovery, camera perception, and the approval-gated firmware workflows. See [CHANGELOG.md](CHANGELOG.md).

## Citation

Every tagged GitHub release is archived by Zenodo, which mints a version DOI and a concept DOI that resolves to the latest release.

- **Concept DOI (all versions):** [10.5281/zenodo.24442025](https://doi.org/10.5281/zenodo.24442025)
- **v0.3.0 DOI:** [10.5281/zenodo.24442026](https://doi.org/10.5281/zenodo.24442026)

Use the version DOI for the exact release you used, or the concept DOI to cite the project in general. Machine-readable metadata lives in [`CITATION.cff`](CITATION.cff) and [`.zenodo.json`](.zenodo.json).

If you use ParoClaw in a project, publication, or demonstration, please cite the release and retain the copyright and license notices.

## License and attribution

Paroclaw is licensed under **GNU General Public License, version 3 only**. See [`LICENSE`](LICENSE).

Copyright (C) 2026 Dhruv Kotian.

Please preserve the copyright and license notices in source copies and modified distributions as required by the GPL. A link back to the upstream Paroclaw repository and a note identifying your fork are also appreciated. The GPL is a copyleft license, not a no-reuse license: it permits reuse under its terms and requires compliance with those terms when distributing covered copies or modifications.
