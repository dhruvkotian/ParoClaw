# ParoClaw

**ParoClaw** is an ESP32-S3 local AI agent library. It connects an ESP32-S3 to an Ollama chat endpoint on the local network and exposes a bounded set of firmware-side hardware tools to the model.

> **Development release:** 0.2.1. Tested by the project maintainer on an ESP32-S3 with Arduino-ESP32 core 3.x and Ollama/Gemma 4. This repository package has not yet been compiled by Arduino CLI in the preparation environment. Please compile against your exact board before deploying it to hardware.

## What it does

- Natural-language interaction with an Ollama-hosted model.
- Tool calling for onboard GPIO48 NeoPixel control, allowlisted GPIO operations, ADC1 reads, PWM, and board status.
- A bounded RGB off/wait/set sequence (0–5000 ms).
- Persistent JSONL event history in LittleFS, with a bounded active log and one rotated archive.
- Keyword-ranked persistent-memory retrieval.
- Firmware-side guard for direct live hardware requests that receive no hardware tool call.
- Deterministic final-response fallback when the model returns empty content after a hardware tool has already run. It reports the saved tool result and does **not** repeat the hardware action.

The ESP32 executes the tools. The model does not execute arbitrary C++ and cannot upload firmware or change network credentials through the exposed tools.

## Hardware and software target

Current release target:

- ESP32-S3 development board.
- Arduino-ESP32 core 3.x (LEDC API used by this firmware).
- Board with an onboard WS2812/NeoPixel connected to GPIO48, as used during development. Change and verify the RGB pin for other boards before use.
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

See [`extras/docs/architecture.md`](extras/docs/architecture.md) for the request/tool/memory flow and [`extras/docs/validation.md`](extras/docs/validation.md) for release validation steps.

## Versioning

This library package is versioned independently from the earlier standalone sketch. The 0.2.1 release includes the empty-model-response recovery and the Arduino library API. See [CHANGELOG.md](CHANGELOG.md).

## License and attribution

Paroclaw is licensed under **GNU General Public License, version 3 only**. See [`LICENSE`](LICENSE).

Copyright (C) 2026 Dhruv Kotian.

Please preserve the copyright and license notices in source copies and modified distributions as required by the GPL. A link back to the upstream Paroclaw repository and a note identifying your fork are also appreciated. The GPL is a copyleft license, not a no-reuse license: it permits reuse under its terms and requires compliance with those terms when distributing covered copies or modifications.
