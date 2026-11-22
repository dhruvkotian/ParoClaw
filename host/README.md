# ParoClaw LAN host app

This standard-library-only Python app provides the browser interface and host-side services for ParoClaw; no pip packages are required. It uses a local Ollama model, SQLite chat history, and the ESP32's authenticated device API. It intentionally exposes no arbitrary shell access.

See [`../docs/ARCHITECTURE.md`](../docs/ARCHITECTURE.md) for the full system architecture, including the hardware discovery pipeline and where each host module fits.

## Features at a glance

- **Chat and device status:** natural-language chat with Ollama, plus host/Ollama/device connectivity status.
- **Persistent self-model and world state:** SQLite tables hold identity, purpose, body entities and status, capabilities, goals, open uncertainty, an append-only event log, and timestamped observations. Every observation carries its source, timestamp, confidence, provenance (`direct` vs `inferred`), and a TTL-derived freshness flag. `world_state` reads it; `set_goal` and `note_uncertainty` update it. `GET /api/world` returns the same snapshot as JSON.
- **Eye (Vision Lab):** `camera_snapshot` captures one authenticated JPEG from the ESP32-S3-CAM and attaches it to the next model message for direct visual inspection; `camera_detect` reads YOLO labels from the Vision Lab dashboard when it is running. Each capture gets a short frame ID; a new frame clears the previous scene, and the prompt labels any earlier scene as previous, not current. After the first capture, `camera_snapshot` is removed from the turn's tool list so the model describes the image instead of recapturing. Boilerplate, "I will describe it" announcements, and long refusals that talk about tools or timestamps are retried once and never stored as scenes. Capture-on-request only: no recording, no continuous stream.
- **Experience memory and self-correction:** every tool outcome is recorded in SQLite. Recurring failures, a working example of the same tool, and short model-distilled lessons are injected into later turns, and `recall_experience` lets the agent query its own history. Set `PAROCLAW_REFLECT=0` to disable the post-turn reflection call.
- **Device discovery:** `i2c_scan` results are stored as persistent device profiles (confirmed, candidate, or unknown) with evidence and first/last seen. `identify_device` ranks known parts for an address and confirms one only when an observed ID value matches the catalog. `device_inventory` lists what has been found. Read-only `i2c_read_register` and bounded `i2c_dump` probes are hidden unless the connected firmware advertises them.
- **Bounded hardware tools:** I²C scan, read-only SX127x/Ra-02 LoRa probe, onboard RGB control, allowlisted GPIO/ADC/PWM, and persistent LittleFS memory search/recent entries. The current body has **no I²C sensors and no display attached**; TMP117, MAX30102, and OLED tools therefore report missing hardware. Only the Ra-02/SX127x radio and the onboard WS2812 RGB are connected.
- **Registry workflow:** search Arduino Library Registry versions and create pinned install requests. Each install and dependency requires its own approval; installs use the project workspace.
- **Firmware edits and builds:** read bounded ranges of approved source, propose single-file diffs for review, and compile fixed 4 MB SuperMini or N16/R8 DevKit profiles.
- **OTA approval:** a successful matching-profile build creates a separate approval. Approval starts a background upload job; the UI polls status and displays parsed upload percentage, reboot, and authenticated health-check stages.
- **Explicit gates:** asking the model to propose/install/edit/build does not itself approve those changes. Compilation never flashes firmware. OTA requires a separate human approval.
- **Chat history:** browser conversations are kept in the host's SQLite database; device event memory is separate and stored on ESP32 LittleFS.

The device tools are firmware-reported operations and readings, not independent physical verification. The current body has no I²C sensors or display, so TMP117, MAX30102, and OLED tools report missing hardware and must not be treated as readings. Only the eye can confirm an actuator outcome that has no electronic read-back, such as RGB colour.

`lora_probe` is a read-only SPI probe for an SX127x module such as the Ra-02 (SX1278). It reads the version, modem, operating-mode and frequency registers and never transmits or writes a radio register. A Ra-02 is an SPI part, so `i2c_scan` will never find it. Default pins are SCK=12, MISO=13, MOSI=11, NSS=10 and RESET=14; pass `reset=-1` when RESET is tied high, or `try_common=true` to scan common NSS pins. The Ra-02 is 3.3 V only and needs its antenna attached before any transmit-capable code.

## Self-model and world state

`host/world.py` is the agent's persistent representation of itself, not a prompt paragraph. It seeds identity, purpose, principles, body entities, and can/cannot capabilities, then stores live state in SQLite (`PAROCLAW_WORLD_DB`, default `data/paro_world.sqlite3`). The seeded body is `body:devkit`, `body:i2c`, `body:lora` (Ra-02/SX127x), `body:rgb` (onboard WS2812), and `eye:s3cam`. Absent sensors are not seeded, and startup prunes stale sensor entities from older databases.

| Table | Purpose |
|---|---|
| `self_model` | identity, purpose, principles, capabilities |
| `entities` | body parts and devices with status and `last_seen` |
| `observations` | keyed values with source, timestamp, confidence, provenance, TTL |
| `events` | append-only log of tools, status changes, goals, lessons, perception |
| `goals` | active, done, or blocked objectives |
| `uncertainties` | open questions and their evidence |

Each turn injects a compact, bounded rendering of this state into the system prompt. Tool results are translated into observations by `world.ingest_tool_result`; camera scenes are stored as `inferred` observations from `gemma4:e4b`. Stale observations are labelled so the agent re-checks them before acting. At startup the host probes the body and eye once to seed direct observations.

## Eye: Vision Lab camera and YOLO

The eye is the existing Vision Lab firmware on the ESP32-S3-CAM; it is not merged into the DevKit body because the camera pins collide with the body's I²C and LoRa wiring.

- Direct path: `PAROCLAW_CAMERA_URL` (for example `http://192.168.0.181`) plus `PAROCLAW_CAMERA_TOKEN`, the same bearer token the firmware uses. `camera_snapshot` fetches `/snapshot`, verifies the JPEG magic bytes, caps the payload (`PAROCLAW_CAMERA_MAX_BYTES`), and returns the frame for model inspection without writing it to disk.
- Detector path: `PAROCLAW_VISION_URL` (default `http://127.0.0.1:8765`) points at the Vision Lab dashboard. Start it on the host PC with `./run.sh --camera http://192.168.0.181`; `camera_detect` then reads `/api/state` for YOLO labels, confidence, inference time, and frame age.
- Capture policy: one frame per tool call, 320×240, on request only. No recording or streaming.
- Privacy: camera frames stay on the LAN. For a remote provider, images are withheld unless `PAROCLAW_LLM_ALLOW_IMAGES=1`; base64 payloads are never redacted or written to the experience database or event log.

## Model providers: local or remote

`host/llm.py` keeps the tool loop provider-neutral. The default is unchanged: local Ollama. Set `PAROCLAW_LLM_PROVIDER=openai` to use any OpenAI-compatible `/chat/completions` endpoint.

| Provider | Configuration |
|---|---|
| Local Ollama (default) | `PAROCLAW_LLM_PROVIDER=ollama`, `OLLAMA_MODEL` |
| OpenRouter / Groq / Together / Fireworks | `PAROCLAW_LLM_PROVIDER=openai`, `PAROCLAW_LLM_BASE_URL`, `PAROCLAW_LLM_API_KEY`, `PAROCLAW_LLM_MODEL` |
| vLLM / LM Studio / llama.cpp server | same, with a LAN base URL and a placeholder key |
| Cloudflare Worker gateway | same, pointing at the Worker's `/v1` URL; see [`../cloudflare/llm-gateway/`](../cloudflare/llm-gateway/README.md) |

Local Ollama requests `PAROCLAW_OLLAMA_NUM_CTX` tokens of context (default `8192`). The 4096 default overflows on a camera turn once the system prompt, tool schemas, history and image are combined. It has no effect on a remote provider.

Remote mode changes where inference happens, not what the agent can do. It also means **device state and tool results leave the LAN**. `PAROCLAW_LLM_REDACT=1` (the default for remote providers) replaces IPv4 addresses, MAC addresses, bearer-looking strings, and long hex tokens before sending; this is best-effort, not anonymity. Use `PAROCLAW_CLOUD_BLOCK_TOOLS=read_firmware_source,...` to withhold selected tool results entirely. Keep `PAROCLAW_DEVICE_TOKEN` and `PAROCLAW_WEB_PASSWORD` out of any remote provider configuration.

## Run it on the AI PC

The recommended host is the Arch Linux PC running Ollama (`192.168.0.240`). That keeps inference local and lets a later build worker use that PC's Arduino CLI. From a checkout of this repository on that PC:

1. Copy `host/.env.example` to `host/.env`.
2. Set `PAROCLAW_DEVICE_TOKEN` to the matching `AGENT_DEVICE_TOKEN` from the local, uncommitted `Paroclaw_v2.3ds/config.h` used to build the ESP32 firmware. The two values must be byte-identical; a mismatch returns `HTTP 401 Unauthorized`. To compare without printing either secret, check their lengths and SHA-256 prefixes (see `docs/ARCHITECTURE.md` §16.4).
3. Choose a private `PAROCLAW_WEB_PASSWORD` of at least 12 characters.
4. Check `PAROCLAW_DEVICE_URL` against the ESP32's current DHCP address. Reserve that address in the router, or update this value when it changes.
5. Start the app:

   ```sh
   cd ParoClaw/host
   ./run.sh
   ```

6. Open `http://192.168.0.240:8000` from a device on the same trusted LAN and enter the web password.

To enable the eye, set `PAROCLAW_CAMERA_URL` to the camera's LAN address and `PAROCLAW_CAMERA_TOKEN` to the same private bearer token used by the Vision Lab camera firmware (copy it from the Vision Lab PC `.env`; never commit it). Optionally start the Vision Lab dashboard on the same PC for YOLO labels:

```sh
cd ~/vision-lab/pc
./run.sh --camera http://192.168.0.181
```

The ESP32 must be running matching host-API firmware. Its protected endpoints are `GET /api/v1/status` and `POST /api/v1/tool`; GPIO validation is applied on both host and firmware. The firmware development workspace is separate from host code and selected with `PAROCLAW_FIRMWARE_DIR`. The web app binds to `0.0.0.0`, requires the configured password for API calls, and does not log chat contents or credentials. It uses plain HTTP, so use it only on a trusted LAN; do not port-forward it or expose it to the internet.

## Current host tools

The web UI includes direct Registry search/version selection, install-request buttons, approval cards with confirmation dialogs, a build-profile selector, and an OTA-target address/profile selector. Development tools can read bounded source ranges and propose single-file firmware patches. Pinned libraries install into the project workspace only; dependency auto-install is disabled, so each dependency must also be searched, pinned, and explicitly approved. N16/R8 has a 5 MiB OTA app slot; 4 MB has a 1.5 MiB slot. A successful build creates a separate pending OTA approval only when it matches the saved target profile. Saving a target does not probe or flash it; the target must actually match the selected profile and run firmware with matching OTA/API credentials. The firmware workspace is private and includes local `config.h`.

### Typical workflow

1. Connect and use **Check status** to confirm Ollama and the intended ESP32 are reachable.
2. Set the OTA target's LAN address and actual hardware profile. This only saves configuration; it does not detect or flash the board.
3. Compile the matching firmware profile. Review the resulting build size and pending approval.
4. Approve an OTA only after checking the target and build details. The browser displays the upload percentage when reported by Arduino CLI, followed by reboot and health-check status.
5. Wait for a terminal result. If the browser loses connection, refresh and inspect the same job; do not start another approval while an upload may still be active. If the outcome is uncertain, check the device status and host service logs before retrying.

For a board change, connect the intended ESP32 to the LAN and confirm it has matching OTA-enabled firmware first. In the UI, set **OTA target** to its private IP and profile; compile that same profile, inspect the pending OTA card, and confirm the upload. A blank/new board needs a first USB flash because network OTA is unavailable until it is booted with Wi-Fi and OTA credentials. The web uploader does not auto-detect a board's flash/PSRAM size. Laptop-local build and confirmation-gated USB-flash instructions are in [`../../firmware-flash/README.md`](../../firmware-flash/README.md).

### Device and instance limits

- One running host instance stores one OTA target; all tabs connected to it share the same target and approval queue. The current UI is not a multi-device dashboard.
- Running isolated instances on separate ports with separate state directories and databases is a possible advanced setup, but is not yet packaged or documented as a supported multi-device deployment.
- OTA progress is based on percentage output emitted by Arduino CLI. Connecting and health-check stages are shown separately; percentage granularity depends on the uploader output.
- If an OTA approval fails or its result is ambiguous, inspect the job/device/service state before attempting another upload. An HTTP/browser error alone does not prove that no upload started.

## Smoke checks

```sh
python3 -m py_compile app.py devtools.py experience.py world.py camera.py llm.py device_catalog.py
cd tests && python3 test_world_camera.py && python3 test_turn_camera.py && python3 test_reflect.py && python3 test_camera_freshness.py && python3 test_discovery.py
```

With `.env` configured, start the service and use **Check status**. It should report Ollama and the ESP32 API as online before sending a chat request.
