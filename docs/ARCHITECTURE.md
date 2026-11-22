# ParoClaw architecture

This document describes ParoClaw as it is built today, where each piece lives, how the
pieces talk to each other, and how the hardware-discovery pipeline is meant to grow.
It supersedes [`../extras/docs/architecture.md`](../extras/docs/architecture.md), which
only describes the older serial-only firmware flow.

Status labels used below:

- **Implemented** — present in the code in this repository and exercised.
- **Partial** — the mechanism exists but is narrower than the full design.
- **Proposed** — designed here, not yet implemented.

---

## 1. What ParoClaw is

ParoClaw is a local-first embodied agent. It is not a chatbot with a serial port bolted
on. It has three explicitly separated parts:

| Part | Role | Hardware |
|---|---|---|
| **Body** | Acts and senses the physical world | ESP32-S3 DevKit N16R8, onboard WS2812 RGB, Ra-02 / SX1278 LoRa |
| **Eye** | Sees | ESP32-S3-CAM running the separate Vision Lab firmware |
| **Nervous system** | Thinks, remembers, decides, verifies | LAN host running a local LLM, the world model, the experience store, the YOLO dashboard, and the approval queue |

The body and eye are separate boards on purpose: the camera pinout collides with the
body's I²C and LoRa wiring. The DevKit is the body; the S3-CAM is the eye.

The agent's self-model is **data**, not a prompt paragraph. It lives in SQLite, is
rendered into the prompt each turn, is updated from tool results, and is inspectable
over HTTP. That is the central architectural claim.

The current physical build has **no I²C sensors and no display attached**. The I²C bus
is live and empty; the only attached peripheral is the Ra-02 LoRa module (connected for
testing). The firmware still contains TMP117, MAX30102, and OLED tools, but they report
missing hardware instead of inventing readings.

---

## 2. Design principles

1. **The model proposes, the host disposes.** The LLM never executes arbitrary code.
   It selects from a fixed tool schema; the host validates arguments; the firmware
   validates again.
2. **Evidence over assertion.** A device is "confirmed" only when a documented identity
   register matches. An address alone is a candidate. A scene description is `inferred`,
   not `direct`.
3. **Every observation has provenance.** Source device, timestamp, value, confidence,
   `direct` vs `inferred`, and a freshness TTL. Stale data is labelled stale, not reused
   silently.
4. **Irreversible actions are gated.** Library installs, firmware edits, compiles, and
   OTA deployment are staged as pending approvals and require a human.
5. **Read-only by default at the hardware boundary.** Probing reads documented registers.
   Writes to unknown devices are not a normal operation.
6. **Local-first.** The default model is local Ollama `gemma4:e4b`; remote providers are
   opt-in. Images are not sent to remote providers unless explicitly allowed.
7. **No secrets in code, logs, or prompts.** Tokens and passwords live in private `.env`
   files and firmware `config.h`, both excluded from source control.

---

## 3. System topology

```text
                         LAN (private)
  ┌──────────────────────────────────────────────────────────────────┐
  │                                                                  │
  │   ┌────────────────────┐          ┌───────────────────────────┐  │
  │   │  Body              │          │  Eye                      │  │
  │   │  ESP32-S3 DevKit   │          │  ESP32-S3-CAM             │  │
  │   │                    │          │  (Vision Lab firmware)    │  │
  │   │  • onboard RGB 48  │          │                           │  │
  │   │  • I²C SDA=8 SCL=9 │          │  GET /status              │  │
  │   │  • SPI Ra-02 LoRa  │          │  GET /snapshot  (JPEG)    │  │
  │   │  • LittleFS log    │          │  GET /stream              │  │
  │   │  • GPIO/ADC/PWM    │          │  bearer-token auth        │  │
  │   │                    │          └─────────────┬─────────────┘  │
  │   │  GET  /api/v1/status│                       │ frames          │
  │   │  POST /api/v1/tool  │                       │                 │
  │   │  Arduino OTA        │                       │                 │
  │   └─────────┬──────────┘                       │                 │
  │             │ tool calls / results              │                 │
  │             ▼                                   ▼                 │
  │   ┌──────────────────────────────────────────────────────────┐   │
  │   │  Nervous system — host (Python, port 8000)               │   │
  │   │                                                          │   │
  │   │  app.py        turn loop, 33 tools, validation, HTTP UI  │   │
  │   │  llm.py        provider adapter (local Ollama default)   │   │
  │   │  world.py      self-model / entities / observations /    │   │
  │   │                events / goals / uncertainty (SQLite)     │   │
  │   │  experience.py tool outcomes, lessons, recall (SQLite)   │   │
  │   │  camera.py     eye client + YOLO state reader            │   │
  │   │  devtools.py   registry search, diffs, compile, OTA gate │   │
  │   │                                                          │   │
  │   │  local model: gemma4:e4b (Ollama)                        │   │
  │   └───────────────┬──────────────────────────────────────────┘   │
  │                   │ loopback                                     │
  │                   ▼                                              │
  │   ┌──────────────────────────────────────────────────────────┐   │
  │   │  Vision Lab dashboard (127.0.0.1:8765)                   │   │
  │   │  YOLO11n on RTX 3060 / CPU fallback                      │   │
  │   │  GET /api/state, GET /api/frame.jpg, POST /api/analyze   │   │
  │   └──────────────────────────────────────────────────────────┘   │
  │                                                                  │
  └──────────────────────────────────────────────────────────────────┘
```

The host binds the HTTP UI/API to the LAN. The Vision Lab dashboard binds to loopback
only and is reached through an SSH tunnel when a human wants to watch it.

---

## 4. What exists where

### 4.1 Repository layout

```text
Paroclaw/                          repository root
├── ParoClaw/                      library, host, docs, public-facing project
│   ├── host/                      the nervous system
│   │   ├── app.py                 turn loop, tool schema, validation, HTTP API
│   │   ├── llm.py                 provider adapter, image messages, redaction
│   │   ├── world.py               self-model and world state (SQLite)
│   │   ├── experience.py          outcome store and lessons (SQLite)
│   │   ├── camera.py              eye client and YOLO reader
│   │   ├── devtools.py            registry, diffs, compile, OTA approvals
│   │   ├── index.html             single-page host UI
│   │   ├── run.sh                 loads .env, starts app.py
│   │   ├── .env.example           documented configuration surface
│   │   └── tests/                 world, camera, turn, reflection tests
│   ├── src/                       Arduino library wrapper (Paroclaw.cpp/.h)
│   ├── docs/ARCHITECTURE.md       this document
│   ├── extras/docs/               older architecture, validation, screenshots
│   └── README.md                  project overview
├── Paroclaw_v2.3ds/               active ESP32-S3 body firmware
│   ├── Paroclaw_v2.3ds.ino        main sketch, executeTool, device API
│   ├── SensorCatalog.h            address + ID-register catalog
│   ├── ToolTypes.h                ToolResult, ToolStatus, HwGroup
│   ├── LoraProbe.h                read-only SX127x register probe
│   ├── config.example.h           config template (config.h is private)
│   ├── build.sh                   fixed-profile build helper
│   ├── deploy-ota.sh              OTA helper
│   ├── partitions_*.csv           flash layouts (4 MB and 16 MB)
│   └── SETUP.md                   build, flash, OTA, runtime behavior
├── Paroclaw_v0.2/                 previous firmware revision
├── firmware-flash/                local flashing helpers
└── library-registry-clean/        local Arduino registry snapshot
```

The eye firmware lives outside this repository at `~/esp/vision-lab` on the laptop and
`~/vision-lab` on the PC. It is intentionally independent: it does not import or call
ParoClaw.

### 4.2 Where each responsibility lives

| Responsibility | File |
|---|---|
| Prompt construction, tool schema, tool dispatch | `ParoClaw/host/app.py` |
| Argument validation and GPIO/ADC allowlists | `ParoClaw/host/app.py` |
| Provider selection, image message parts, redaction | `ParoClaw/host/llm.py` |
| Self-model, observations, events, goals, uncertainty | `ParoClaw/host/world.py` |
| Tool outcome history, failure classification, lessons | `ParoClaw/host/experience.py` |
| Eye HTTP client, JPEG validation, YOLO reader | `ParoClaw/host/camera.py` |
| Arduino registry search, diffs, compile, OTA approval | `ParoClaw/host/devtools.py` |
| Physical tool execution | `Paroclaw_v2.3ds/Paroclaw_v2.3ds.ino` |
| Address and ID-register identity catalog | `Paroclaw_v2.3ds/SensorCatalog.h` |
| Read-only LoRa register probe | `Paroclaw_v2.3ds/LoraProbe.h` |
| Camera capture and HTTP endpoints | Vision Lab `device/main/main.cpp` |
| YOLO detection and scene analysis | Vision Lab `pc/vision.py` |

---

## 5. Runtime architecture

### 5.1 Turn lifecycle (implemented)

A chat turn is a bounded loop, not a single model call.

```text
POST /api/chat
   │
   ├─ authenticate (bearer token / web password)
   ├─ load last 16 messages for the session
   ├─ load world state + recent lessons + tool schema
   ├─ build system prompt
   │
   ▼
LLM call  ──────────────────────────────────────────────┐
   │                                                    │
   ├─ text answer ──► save turn ──► reflect ──► respond │
   │                                                    │
   └─ tool_calls                                        │
        │                                               │
        ├─ validate name against 33-tool allowlist      │
        ├─ validate arguments (pins, ranges, enums)     │
        ├─ dispatch                                     │
        │    ├─ host-local tool (world, camera, memory) │
        │    ├─ dev/approval tool (registry, diff)      │
        │    └─ device tool ──► POST /api/v1/tool       │
        │                          │                    │
        │                          ▼                    │
        │                     firmware executeTool      │
        │                          │                    │
        │                          ▼                    │
        │                     ToolResult {status,text}  │
        │                                               │
        ├─ record outcome in experience store           │
        ├─ ingest result into world state               │
        ├─ append tool result to message history        │
        └─ loop (bounded rounds / calls) ───────────────┘
```

The loop is bounded to 4 rounds and 6 tool calls per turn (`MAX_TOOL_ROUNDS`,
`MAX_TOOL_CALLS`), so a confused model cannot spin forever. A turn that produces no
answer or hits the bound is recorded as a failure and can produce a lesson.

### 5.2 Tool call path and double validation (implemented)

1. The model emits `tool_calls` against a JSON schema.
2. `validate_tool_args` in `app.py` checks:
   - the name is in the 33-tool set;
   - GPIO pins are in `GPIO_ALLOWLIST` (GPIO8/9 reserved for I²C);
   - ADC pins are in `ADC_ALLOWLIST`;
   - RGB channels are 0–255 and brightness 0–100;
   - LoRa pins are allowlisted integers;
   - display text is 1–240 characters;
   - goal/uncertainty text is bounded and the action is a known enum.
3. The host sends the call to the device API with a bearer token.
4. Firmware `executeTool` re-checks the name, takes a recursive mutex, rejects calls
   during OTA, and applies its own pin/argument checks.
5. The result is a structured `ToolResult` with `ok`, `rejected`, or `error`.

The model cannot send C++, cannot open a shell, and cannot bypass the schema.

### 5.3 Startup probe (implemented)

On boot, `probe_world()` writes direct observations into the world model:

- `board_status` → body, I²C, OTA, API readiness, memory;
- `lora_probe` → radio version, modem, mode, frequency;
- eye `/status` → camera online and resolution.

This is why the agent's first self-report is grounded in live evidence rather than
assumptions. The probe also prunes stale entities from older configurations (for
example, an OLED or MAX30102 that is no longer attached) so the self-model cannot keep
claiming hardware that is physically absent.

### 5.4 Camera path (implemented)

```text
camera_snapshot
   │
   ├─ GET {PAROCLAW_CAMERA_URL}/snapshot  (Authorization: Bearer …)
   ├─ verify JPEG magic (FF D8) and size cap
   ├─ GET /status for resolution and frame count
   ├─ hash the frame → frame_id (8 hex chars)
   └─ return {result, frame_id, image_b64, image_mime, camera}

app.py
   ├─ clear the previous eye.scene (a new frame supersedes it)
   ├─ attach the JPEG as an imperative image message:
   │    "New camera frame <id> … describe only what is visible"
   ├─ refresh the system prompt so the old scene cannot reappear
   ├─ remove camera_snapshot from the tool list after the first capture
   ├─ deduplicate same-message repeats: a second camera_snapshot returns
   │    "Frame <id> is the current frame … describe it now" and attaches
   │    no second image
   ├─ reject boilerplate, instruction echoes, and meta refusals (including
   │    long ones that mention tools, frames, or timestamps), retry once
   │    with a focused no-tool prompt
   ├─ record eye.scene only when the reply is a real description,
   │    tagged with the frame_id that produced it
   └─ strip base64 from events and experience records
```

The frame ID is the freshness contract. `eye.scene` and `eye.scene_frame_id` must
match the latest `eye.frame_id`; if they do not, the scene is treated as a
previous interpretation, not the current view.

The Vision Lab dashboard's scene analysis is deliberately on-demand and does not
auto-update. `/api/state` includes `analysis_age_seconds`, and the dashboard labels
the analysis with its age and tells the viewer to click **Describe this scene** to
refresh it.

`camera_detect` is separate: it reads `GET /api/state` from the Vision Lab dashboard and
returns structured YOLO labels, confidences, and frame age. It does not capture a frame.

Capture is one frame per tool call at 320×240. There is no recording and no continuous
stream to the model. Remote providers receive no image unless
`PAROCLAW_LLM_ALLOW_IMAGES=1`.

### 5.5 Verification (implemented)

The system prompt requires the agent to verify physical outcomes rather than assert them.

| Outcome type | Verification method |
|---|---|
| GPIO write | `gpio_read` read-back |
| RGB colour | `camera_snapshot`, then `CONFIRMED` / `NOT CONFIRMED` / `INCONCLUSIVE` |
| OLED pixels | camera (when a display exists) |
| I²C identity | ID-register match, otherwise candidate |
| LoRa presence | read-only register values |
| Sensor value | device-reported read, labelled as a reading, not a certification |

A failed verification is a first-class outcome: it is recorded and can become a lesson.

### 5.6 Reflection and learning (implemented)

After a turn with failures, if `PAROCLAW_REFLECT=1`, the host asks the model to distil
up to three short lessons. If the model returns none, a deterministic fallback stores
the failure detail as a lesson. The lesson is stored against the tool in the experience store, injected
into later prompts (up to `PAROCLAW_EXPERIENCE_PROMPT_LIMIT`), and queryable through
`recall_experience`. This is prompt-level learning, not weight updates.

---

## 6. The self-model and world state

`world.py` owns one SQLite database (`PAROCLAW_WORLD_DB`, default
`data/paro_world.sqlite3`). It is the agent's persistent representation of itself and
its situation.

### 6.1 Schema (implemented)

| Table | Contents |
|---|---|
| `self_model` | identity (name, purpose, principles) and can/cannot capabilities |
| `entities` | body and world entities: id, kind, label, status, last seen, capabilities, metadata |
| `observations` | keyed observations: value, source, timestamp, confidence, provenance, TTL |
| `events` | append-only event log: kind, source, summary, JSON data, timestamp |
| `goals` | persistent goals with status |
| `uncertainties` | open/resolved unknowns with evidence |

The experience store is a second SQLite database (`experience` table) owned by
`experience.py`.

### 6.2 Seeded body (implemented)

```text
body:devkit   ESP32-S3 DevKit N16R8   gpio, adc, pwm, rgb, i2c, lora_probe, memory
body:i2c      I²C bus SDA=8 SCL=9     scan, identify
body:lora     Ra-02 / SX1278 (SPI)    probe_read_only
body:rgb      onboard WS2812 GPIO48   set_color
eye:s3cam     ESP32-S3-CAM            snapshot, stream, status
```

No sensor entities are seeded, because none are attached. If hardware is added later,
it is added to `BODY` and the self-model picks it up; the startup reconciliation stops
pruning it.

### 6.3 Observation contract (implemented)

Every observation carries:

| Field | Meaning |
|---|---|
| `key` | stable name, e.g. `body.lora.version` |
| `value` | JSON value |
| `source` | device or subsystem that produced it, e.g. `body:lora`, `eye:s3cam` |
| `ts` | when it was observed |
| `confidence` | 0.0–1.0 |
| `provenance` | `direct` (device reported) or `inferred` (model concluded) |
| `ttl` | seconds before it is stale |
| `stale` | computed at read time |

This is what lets the agent distinguish "the radio reported version 0x12 five seconds
ago" from "I think there is a radio." Freshness is computed at render time, so a stale
observation is visibly stale instead of silently trusted.

### 6.4 Prompt rendering (implemented)

`format_for_prompt()` renders a compact view: identity, capabilities, body status,
fresh non-stale observations, goals, open uncertainty, recent events, and lessons. The
full state is available to the agent through the `world_state` tool and to a human
through `GET /api/world`.

### 6.5 Ingestion (implemented)

`ingest_tool_result(name, args, result)` maps tool outcomes to world updates. Examples:

- `board_status` → body readiness, I²C state, memory;
- `lora_probe` → radio version, modem, mode, frequency, entity active;
- `rgb_set_color` → RGB state and entity active;
- `camera_snapshot` → scene and eye observations;
- `i2c_scan` → candidate/confirmed device events and uncertainty.

Ingestion is deliberately explicit. A tool result does not magically become truth; it
becomes a typed observation with a source and confidence.

---

## 7. Experience and learning loop

`experience.py` records every tool outcome with the tool name, sanitized arguments,
outcome class, detail, and timestamps. It classifies results into successes and
failures, keeps a working example per tool, prunes old rows, and exposes:

- `recent_failures()` for prompt injection;
- `attach_lesson(tool, lesson)` for post-turn reflection;
- `search(query, tool, limit)` for `recall_experience`;
- `stats()` for the UI.

The loop is:

```text
tool outcome → classify → store → (if failure) reflect → lesson
      → inject into later prompts → agent retries differently
```

This is the mechanism that fixed real failures during development: rejected GPIO pins
and an ADC pin rejection produced two lessons, and later turns stopped repeating them.

---

## 8. Tool catalog

### 8.1 Host-local tools (9, implemented)

| Tool | Purpose |
|---|---|
| `world_state` | Read the self-model, body status, fresh observations, goals, uncertainty |
| `set_goal` | Add, complete, or block a persistent goal |
| `note_uncertainty` | Record or resolve an unknown, with evidence |
| `recall_experience` | Search past outcomes and lessons |
| `camera_snapshot` | Capture one JPEG from the eye and attach it |
| `camera_detect` | Read YOLO detections from the Vision Lab dashboard |
| `device_inventory` | List persisted I²C device profiles and their evidence |
| `identify_device` | Rank parts for an address; confirm only from an ID value |

### 8.2 Device tools forwarded to firmware (20, implemented)

| Group | Tools |
|---|---|
| Status | `board_status` (also advertises the firmware's host-API tool list) |
| Discovery | `i2c_scan`, `i2c_read_register`, `i2c_dump` |
| Radio | `lora_probe` (read-only) |
| Sensors | `tmp117_read`, `max30102_read` (report missing hardware today) |
| Display | `display_text`, `display_clear` (report missing hardware today) |
| RGB | `rgb_set_color`, `rgb_off`, `rgb_blink` |
| GPIO/ADC/PWM | `gpio_set_mode`, `gpio_write`, `gpio_read`, `gpio_analog_read`, `gpio_pwm` |
| Memory | `memory_recent`, `memory_search`, `memory_stats` |

The firmware also implements `rgb_off_then_set` (a timed off→set sequence) but the host
does not expose it.

### 8.3 Development and approval tools (5, implemented)

| Tool | Effect |
|---|---|
| `arduino_registry_search` | Search the Arduino Library Registry, return pinned versions |
| `propose_registry_install` | Stage a pending install of one exact version; does not install |
| `read_firmware_source` | Read a bounded line range of an allowlisted source file |
| `propose_firmware_edit` | Stage a unified diff for one allowlisted file; does not apply |
| `compile_firmware` | Build one fixed ESP32-S3 profile; never flashes |

Library install, firmware edit application, and OTA deployment each require a human
approval through the host UI or `POST /api/approvals/{id}/approve`.

---

## 9. Hardware discovery and identification

This is the part the project is being extended toward. The goal: the agent should not
need a hardcoded list of what is plugged in. It should enumerate buses, look up
addresses, verify identities from registers, identify unknowns with external evidence,
resolve a driver library, and remember the result.

### 9.1 What exists today (implemented)

`i2c_scan` in firmware:

1. Enumerates 7-bit addresses `0x08`–`0x77`.
2. For each ACK, looks up `SENSOR_CATALOG` in `SensorCatalog.h`.
3. If the catalog entry has an ID register, reads it and compares:
   - `SENSOR_ID_EXACT` — full 16-bit match;
   - `SENSOR_ID_MASKED` — masked match;
   - `SENSOR_CANDIDATE` — address-only, no identity claim.
4. Reports the address, the verified identity (if any), a suggested Arduino library
   search term, and a note.
5. Host ingestion turns this into device observations and, for unresolved hits, open
   uncertainty.

The catalog currently covers:

- **Verified by ID register:** TMP117, ADS1115, MCP9808, LIS3DH, HMC5883L, BNO055,
  VL53L0X, TCS34725, TSL2591, APDS9960, INA219, MPU6050, MPU9250, BME280, BMP280,
  BME680, BMP388, BMP180, LPS22HB, LPS25HB, MAX30102.
- **Address-only candidates:** SH1106/SSD1306 OLED, SHT31, SHT4x, DS3231, AHT20,
  BH1750 (two addresses), SCD4x, SGP30, Si7021/HTU21D.

The catalog is data, not logic: adding a device is adding a row with its address range,
ID register, expected value, mask, verification mode, library hint, and note. The
catalog header documents the conservative rule: only documented, read-only ID reads are
allowed, and parts with read side effects or no ID register are never claimed as
identified.

This already implements the core of the requested behavior for I²C: **scan address →
search the DB for modules in that address range → verify with the ID register → report
confirmed vs candidate.**

### 9.1b First discovery slice (implemented)

The first slice is now wired end to end:

- `host/device_catalog.py` mirrors the firmware catalog and is drift-tested against
  `SensorCatalog.h`, so the host can rank candidates without guessing.
- `identify_device` takes an address and, optionally, an observed ID value. It returns
  `confirmed`, `candidate`, or `unknown`, the exact documented ID register to probe, and
  the suggested library. It never treats an address alone as an identity.
- Firmware adds two read-only probes. `i2c_read_register` reads 1–2 bytes from one
  register; `i2c_dump` reads a bounded 1–16 byte range and requires
  `confirm_read=true` because some registers have read side effects.
- The firmware advertises its host-API tool list in `/api/v1/status`. The host hides
  discovery tools that the running firmware does not advertise, so an older build is
  never asked to execute an unknown tool.
- `i2c_scan` ingestion now writes a persistent `devices` row per address with status,
  name, confidence, provenance, library hint, evidence, and first/last seen. Addresses
  that stop answering are marked `absent`, not deleted.
- `device_inventory` exposes the stored profiles to the model.

Still missing: web-search-assisted identification, SPI/1-Wire/UART enumeration, a
verified read recipe per device, and automatic library resolution tied to a profile.

### 9.2 Target discovery pipeline (proposed)

The full pipeline is a state machine, not a single scan.

```text
┌─────────────┐
│  ENUMERATE  │  I²C address scan; SPI CS probe; 1-Wire ROM search;
└──────┬──────┘  UART/USB enumeration where applicable
       │
       ▼
┌─────────────┐
│   LOOKUP    │  match address against local device catalog
└──────┬──────┘  (address ranges, aliases, known conflicts)
       │
       ├── no match ───────────────────────────────┐
       │                                           │
       ▼                                           ▼
┌─────────────┐                             ┌─────────────┐
│   VERIFY    │  read documented ID reg     │  IDENTIFY   │
│             │  exact / masked / none      │  UNKNOWN    │
└──────┬──────┘                             └──────┬──────┘
       │                                           │
       ├── confirmed / candidate ──┐                ├─ bounded read-only dump
       ├── mismatch ──► next candidate             ├─ local catalog search
       └── unreadable ──► uncertainty              ├─ web search (approved)
                                                   ├─ LLM ranking
                                                   └─ record uncertainty
                    │                                    │
                    └──────────────┬─────────────────────┘
                                   ▼
                            ┌─────────────┐
                            │   PROFILE   │  persist device record
                            └──────┬──────┘
                                   │
                                   ▼
                            ┌─────────────┐
                            │  LIBRARY    │  map to Arduino Registry search term
                            │  RESOLVE    │  rank candidates, pin a version
                            └──────┬──────┘
                                   │
                                   ▼
                            ┌─────────────┐
                            │  APPROVE    │  human approves install / firmware change
                            └──────┬──────┘
                                   │
                                   ▼
                            ┌─────────────┐
                            │  INTERFACE  │  bounded read/write recipe from the profile
                            │  & VERIFY   │  one observation with provenance
                            └─────────────┘
```

### 9.3 Stage detail

**Stage 0 — Enumerate.** Start with I²C `0x08`–`0x77`. Extend to SPI (assert each
allowlisted chip-select, read a candidate ID register), 1-Wire (ROM search), and
UART/USB enumeration. Each transport has its own allowlist and timeout. Enumeration is
read-only.

**Stage 1 — Lookup.** Match the address against a local catalog that supports ranges
and conflicts. An address is not an identity: `0x76` may be BME280, BMP280, BME680, or
BMP388; `0x68` may be MPU6050 or DS3231; `0x29` may be VL53L0X, TCS34725, or TSL2591.
The lookup returns a ranked candidate list, not a single answer.

**Stage 2 — Verify.** For each candidate with a documented ID register, read only that
register and compare exact or masked. Outcomes:

- `confirmed` — a documented ID matched; safe to name the part;
- `candidate` — address matched but no safe ID read exists;
- `mismatch` — ID read succeeded but did not match; try the next candidate;
- `unreadable` — device ACKs but the read failed; record uncertainty, do not guess.

**Stage 3 — Identify unknown.** If no candidate matches, collect bounded evidence:
address, ACK behavior, a small read-only register dump over allowlisted ranges, and any
ID-like values. Then:

1. search the bundled catalog and registry snapshot;
2. optionally web-search the address and register values (human-approved, no secrets);
3. ask the local model to rank hypotheses with confidence and cite which evidence
   supports each;
4. store the result as an `unknown` device with an open uncertainty.

The agent must never promote a hypothesis to `confirmed` without a register match or
explicit human confirmation.

**Stage 4 — Profile.** Persist a device record (proposed `devices` table, mirrored as a
world entity):

```json
{
  "id": "device:i2c:0x76",
  "transport": "i2c",
  "address": "0x76",
  "identity": "BME280",
  "status": "confirmed",
  "id_register": "0xD0",
  "id_value": "0x60",
  "id_mask": "0xFF",
  "driver": "Adafruit BME280",
  "library": {"name": "Adafruit BME280 Library", "version": "2.2.4"},
  "read_recipe": [{"name": "temperature_c", "register": "0xFA", "width": 3}],
  "safety": "read_only",
  "provenance": "direct",
  "confidence": 1.0,
  "first_seen": "…",
  "last_seen": "…"
}
```

The profile is reused on the next boot, so rediscovery is fast and the agent does not
re-litigate a known device every turn.

**Stage 5 — Resolve library.** Map the identity to an Arduino Library Registry search
term (already present in `SensorCatalog.h`), call `arduino-cli lib search --json`, rank
by name/author/architecture/sentence/dependencies, and propose one exact name and
version. Installation is a pending approval, never automatic. After install, the
library name and version are written into the profile.

**Stage 6 — Interface and verify.** Use a bounded recipe from the profile to read one
value, attach provenance and confidence, and verify where possible. If the device needs
a driver that does not exist, the agent may propose a firmware edit (unified diff,
allowlisted file) and a compile; deployment still needs approval.

### 9.4 Lower-level access contract (proposed)

The request for "a bit of lower-level access" is reasonable, but it must be bounded.
The contract:

| Capability | Default | Gate |
|---|---|---|
| `i2c_probe(address)` — ACK check | allowed | address range 0x08–0x77 |
| `i2c_read_register(address, reg, len)` | allowed | documented/allowlisted registers, max length, read-only |
| `i2c_dump(address, start, len)` | allowed with cap | bounded range, rate-limited, logged |
| `i2c_write_register(...)` | **disabled** | explicit approval + a profile with a documented init sequence |
| SPI ID read on allowlisted CS | allowed | allowlisted pins, read-only |
| Arbitrary memory / shell / code | **never** | not exposed |

Additional rules:

- Every probe is logged as an event with address, register, result, and source.
- Probes have timeouts and bus-recovery handling; a stuck bus is reported, not retried
  forever.
- Registers with read side effects (FIFOs, one-shot conversions) are excluded unless a
  profile marks them safe.
- Unknown writes are treated as dangerous: they can brick a device or change its
  address, so they are not part of normal discovery.
- The model never sees raw bus control; it sees typed tools with validation.

### 9.5 Implemented vs proposed

| Capability | Status |
|---|---|
| I²C address enumeration | Implemented (`i2c_scan`) |
| Address-range catalog lookup | Implemented (`SensorCatalog.h`) |
| ID-register verification (exact/masked) | Implemented |
| Candidate vs confirmed distinction | Implemented |
| Library hint per match | Implemented (catalog field) |
| Host-side catalog mirror | Implemented (`host/device_catalog.py`, drift-tested against the firmware header) |
| Candidate ranking by address | Implemented (`identify_device`) |
| Unknown-address identification | Partial: address ranking + `unknown` profile + open uncertainty |
| Bounded read-only register probe tool | Implemented (`i2c_read_register`, `i2c_dump`; firmware-advertised) |
| Device profile persistence | Implemented (`devices` table, `device_inventory`) |
| Library ranking and pinned proposal | Partial (`registry_search`, `propose_registry_install`) |
| Approval-gated install and OTA | Implemented |
| SPI/1-Wire/UART enumeration | Proposed |
| Learned device profiles across boots | Proposed |

---

## 10. Safety and security model

### 10.1 Boundaries

| Boundary | Control |
|---|---|
| Model → tool | Fixed JSON schema, 33 tools, argument validation |
| Host → device | Bearer token, LAN only, structured tool API |
| Device → hardware | Firmware allowlists, mutex, OTA lockout, bounded operations |
| Device → flash | LittleFS log only; no arbitrary file access |
| Model → code | No code execution; edits are diffs behind approval |
| Model → network | Registry search only; no arbitrary fetch tool |
| Secrets | Private `.env` and `config.h`; redaction in logs; base64 stripped from events |

### 10.2 Approval-gated actions

- Installing an Arduino library;
- applying a firmware diff;
- compiling a fixed profile (explicit `confirm_compile=true`);
- deploying OTA (separate approval, profile must match the target).

The agent can *propose* all of these. A human approves them.

### 10.3 Honest limitations

- Tool results are firmware-reported, not independently measured. Only the eye can
  confirm an actuator outcome with no electronic read-back.
- `gemma4:e4b` sometimes overstates an unknown as unavailable and may not retry after a
  rejection. Lessons mitigate this but do not eliminate it.
- The world model is symbolic. It is a state store, not a predictive model.
- "Learning" is lesson injection, not training.
- The hardware catalog is small and I²C-only today.

---

## 11. API surface

### 11.1 Host (LAN, bearer auth except `/`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Single-page UI |
| GET | `/api/health` | LLM, provider, device status |
| POST | `/api/chat` | Chat turn with tool loop |
| GET | `/api/world` | Full self-model and world snapshot |
| GET | `/api/approvals` | Pending approvals, build state, target config |
| POST | `/api/approvals/{id}/approve` | Approve an install/edit/OTA |
| POST | `/api/approvals/{id}/reject` | Reject |
| GET | `/api/approvals/{id}/progress` | OTA progress |
| POST | `/api/registry/search` | Library registry search |
| POST | `/api/registry/propose` | Stage an install |
| POST | `/api/build` | Compile a fixed profile |
| POST | `/api/target` | Set device host and profile |

### 11.2 Body firmware (LAN, bearer auth)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/v1/status` | Board status and readiness |
| POST | `/api/v1/tool` | Execute one allowlisted tool |
| — | Arduino OTA | Authenticated firmware update |

### 11.3 Eye (LAN, bearer auth)

| Method | Path | Purpose |
|---|---|---|
| GET | `/status` | Camera status, resolution, frame count |
| GET | `/snapshot` | One JPEG frame |
| GET | `/stream` | MJPEG stream for a human viewer |

### 11.4 Vision Lab dashboard (loopback)

| Method | Path | Purpose |
|---|---|---|
| GET | `/` | Dashboard |
| GET | `/api/state` | Latest detections and frame age |
| GET | `/api/frame.jpg` | Latest annotated frame |
| POST | `/api/analyze` | Send one frame to the local vision model |

---

## 12. Feature list

### Embodiment

- Separate body and eye, each independently addressable over authenticated HTTP.
- Onboard RGB control with colour, brightness, blink, and timed off→set.
- Allowlisted GPIO mode/read/write, ADC1 reads, and LEDC PWM.
- Read-only SX127x/Ra-02 probe: version, modem, mode, frequency.
- Camera snapshot and YOLO detection as two distinct perception paths.
- Frame-ID freshness: each capture is hashed, a new frame invalidates the old
  scene, and any prior scene is labelled as previous rather than current.
- Echo/meta guard: attachment boilerplate, "I will describe it" replies, and long
  refusals that talk about tools, frames, or timestamps are retried once and never
  stored as scene observations.
- Capture is one-shot per turn: after a frame is attached, `camera_snapshot` is
  removed from the tool list so the model describes the image instead of recapturing.

### Self-model

- Persistent identity, purpose, and principles.
- Body entities with live status and capabilities.
- Can/cannot capability list.
- Goals with add/complete/block.
- Uncertainties with add/resolve and evidence.
- Event log with bounded retention.
- Startup reconciliation that removes hardware that is no longer present.

### World state

- Typed observations with source, timestamp, confidence, provenance, TTL.
- Staleness computed at read time.
- Prompt rendering of only fresh state.
- Full state inspectable at `GET /api/world`.
- Explicit ingestion from tool results.

### Learning

- Every tool outcome recorded.
- Failure classification and one-line lesson distillation.
- Lessons injected into later prompts.
- `recall_experience` for on-demand search.
- Working example per tool.

### Verification

- GPIO read-back.
- Camera confirmation of RGB colour with explicit verdicts.
- ID-register identity verification for I²C.
- Read-only radio probe instead of assumed presence.

### Discovery (current)

- I²C scan of `0x08`–`0x77`.
- 31 catalog entries: 21 verified parts and 10 address-only candidate entries.
- Exact and masked ID verification.
- Library hint per match.
- Candidate vs confirmed reporting.
- Empty-bus and missing-hardware handling.

### Discovery (designed)

- Unknown-address identification with bounded evidence, web search, and LLM ranking.
- Bounded read-only register probe tool.
- Device profile persistence and reuse.
- Library ranking and pinned proposal.
- SPI, 1-Wire, and UART enumeration.
- Learned profiles across boots.

### Development and deployment

- Arduino Library Registry search.
- Pinned install proposals.
- Bounded firmware source reading.
- Unified-diff edit proposals.
- Fixed-profile compile with app-slot limit enforcement.
- Approval-gated OTA with progress reporting.
- Profile mismatch blocks OTA.

### Safety and privacy

- 33-tool allowlist with argument validation.
- Double validation in host and firmware.
- No shell, no arbitrary code, no arbitrary network fetch.
- Read-only hardware probing by default.
- Human approval for irreversible actions.
- Secrets in private files only.
- Remote image opt-in.
- Base64 stripped from events and experience.
- Bounded chat history and tool rounds.

### Operations

- Local Ollama default (`gemma4:e4b`).
- Provider-neutral adapter with optional remote providers.
- LAN web UI and JSON API.
- SQLite persistence for chat, world, and experience.
- Fixed 4 MB and 16 MB flash profiles.
- Automated tests for world, camera, turn, and reflection.

---

## 13. What we built and what it does

ParoClaw is a working embodied loop on inexpensive hardware:

1. **It knows what it is.** On boot it reads its own board, radio, and eye, and writes
   those as observations. Ask it what it is and it reports the DevKit, the empty I²C bus,
   the Ra-02, the RGB, and the camera — not a wish list of sensors.
2. **It acts.** It sets the RGB, drives allowlisted GPIO, reads ADC/PWM, scans I²C, and
   probes the radio without transmitting.
3. **It sees.** It captures a still frame from a separate camera board and inspects it
   with a local vision model. It can also read structured YOLO detections from a PC
   dashboard.
4. **It verifies.** It reads back GPIO, uses the camera to confirm colour, and refuses
   to call an address-only I²C hit an identity.
5. **It remembers.** Every tool outcome goes into SQLite. Failures become lessons.
   Lessons come back in later prompts. Goals and uncertainty persist across turns.
6. **It improves its own firmware, with permission.** It can search the Arduino
   registry, read its own source, propose a diff, compile a fixed profile, and stage an
   OTA — but a human approves each irreversible step.

A concrete live sequence from development:

```text
GPIO 9 write        → rejected (reserved for I²C)
GPIO 16 HIGH        → accepted, read-back confirms
RGB red             → accepted
camera_snapshot     → gemma4:e4b describes the scene
verification        → CONFIRMED
ADC pin 3 read      → rejected (not in ADC allowlist)
reflection          → 2 lessons stored
next turn           → agent avoids the rejected pins
```

That is the whole thesis in one run: bounded action, direct observation, independent
verification, recorded failure, and a changed next attempt.

---

## 14. Unique points and positioning

### 14.1 What is uncommon in this combination

- **A formal self-model as database tables.** Identity, body, capabilities, goals,
  uncertainty, and observations are rows, not a paragraph in a system prompt. The state
  is inspectable, diffable, and prunable.
- **Register-evidence identity.** "Confirmed" means an ID register matched. "Candidate"
  means an address matched. The agent is required to keep that distinction.
- **Experience memory tied to physical outcomes.** Lessons are distilled from real tool
  results, not from conversation sentiment.
- **Camera-verified actuation.** The eye closes the loop for outcomes with no electronic
  read-back, with explicit `CONFIRMED` / `NOT CONFIRMED` / `INCONCLUSIVE` verdicts.
- **Self-modification behind approval.** The same agent that operates the body can
  propose and compile its own firmware change, with a human gate before deployment.
- **Local-first on cheap hardware.** A ~$10-class MCU, a camera board, a PC, and a local
  7.5B model. No cloud dependency in the default path.

### 14.2 Closest prior art

| ParoClaw piece | Closest work | Difference |
|---|---|---|
| Tool-calling agent loop | ReAct, LangChain/LangGraph, OpenAI Agents SDK | Bound to a physical ESP32 body |
| Persistent self-model / memory | CoALA, MemGPT/Letta, Generative Agents | Small symbolic SQLite model tied to real hardware |
| Learning from mistakes | Reflexion, Voyager skill library | One-line lessons injected into prompts; no weight updates |
| Perceive → act → verify | Inner Monologue, SayCan | Camera + local VLM on a microcontroller body |
| Embodied foundation models | PaLM-E, RT-2, Gemini Robotics, π0, OpenVLA | Those learn policies at scale; ParoClaw orchestrates tools |
| LLM + robot middleware | ROS-LLM / ROSA-style projects | ROS-scale; ParoClaw is ESP32 + HTTP |
| LLM + microcontroller | ESP32 MCP projects, Xiaozhi, Home Assistant Assist | Usually voice/tool integration without a formal self-model or experience loop |
| Self-modeling machines | Hod Lipson's self-modeling robots | They learn a body schema; ParoClaw declares and observes one |
| World models | Ha & Schmidhuber, Dreamer, Genie | Those are predictive/learned; ParoClaw's is a symbolic state store |

### 14.3 Where it sits

Between research embodied agents (Inner Monologue, Voyager, Reflexion) and hobbyist
ESP32 + LLM projects (Xiaozhi, ESP32 MCP). The closest conceptual stack is **CoALA +
Reflexion + Inner Monologue + Voyager**, implemented on a microcontroller body with a
local vision model and an approval-gated self-modification path.

The discovery pipeline, once complete, adds a second differentiator: **the agent can
identify hardware it was not programmed for**, using address enumeration, ID registers,
external evidence, and a learned device profile — rather than shipping with a fixed
sensor list.

### 14.4 Honest boundaries

- The self-model is hand-seeded and symbolic; it does not learn its morphology.
- It is a state store, not a predictive world model.
- "Learning" is lesson injection, not training.
- Embodiment is tool-mediated, not sensorimotor control.
- The catalog is small and I²C-only today.
- The local model is not always reliable at retrying after a rejection.

---

## 15. Roadmap

Ordered by dependency, not ambition:

1. **Read-only register probe.** Add `i2c_read_register` and `i2c_dump` with allowlists,
   length caps, timeouts, and event logging.
2. **Device profile store.** Add a `devices` table, mirror profiles as world entities,
   and reuse them across boots.
3. **Unknown-device pipeline.** Evidence collection → local catalog search → optional
   web search → LLM hypothesis ranking → uncertainty.
4. **Library resolution.** Rank registry results, pin a version, and write the choice
   into the profile after approval.
5. **SPI and 1-Wire enumeration.** Generalize the same state machine beyond I²C.
6. **Profile-driven tools.** Generate bounded read recipes from a profile instead of
   hardcoding each sensor tool.
7. **Better local model behavior.** Improve retry-after-rejection and uncertainty
   calibration.

Each step keeps the same rule: read-only by default, identity only with evidence,
irreversible actions behind approval.

---

## 16. Configuration and deployment

### 16.1 Host

```bash
cd ParoClaw/host
cp .env.example .env      # then fill in secrets privately
chmod 600 .env
./run.sh                  # loads .env, starts app.py on PAROCLAW_WEB_PORT
```

Key variables: `PAROCLAW_LLM_PROVIDER`, `PAROCLAW_LLM_BASE_URL`,
`PAROCLAW_LLM_MODEL`, `PAROCLAW_DEVICE_URL`, `PAROCLAW_DEVICE_PROFILE`,
`PAROCLAW_DEVICE_TOKEN`, `PAROCLAW_CAMERA_URL`, `PAROCLAW_CAMERA_TOKEN`,
`PAROCLAW_VISION_URL`, `PAROCLAW_WORLD_DB`, `PAROCLAW_WEB_PASSWORD`,
`PAROCLAW_OLLAMA_NUM_CTX`.

`PAROCLAW_OLLAMA_NUM_CTX` defaults to `8192`. The local 4096-token window is too
small for a camera turn once the system prompt, 33 tool schemas, history and an
image are combined; raising it is what keeps snapshot turns inside the model's
context. It only affects the local Ollama provider.

### 16.2 Body firmware

```bash
cd Paroclaw_v2.3ds
cp config.example.h config.h   # fill in privately; never commit
./build.sh 4mb                 # or 16mb
./deploy-ota.sh                # authenticated OTA
```

`SETUP.md` covers profiles, partitions, first flash, and OTA behavior.

### 16.3 Eye

Vision Lab is a separate project. Its device firmware exposes `/status`, `/snapshot`,
and `/stream` with a bearer token; its PC dashboard runs YOLO on loopback. Start the
dashboard with:

```bash
./run.sh --camera http://<eye-ip>
```

### 16.4 Bearer token alignment

The host and body firmware must hold the **same** device token:

- host: `PAROCLAW_DEVICE_TOKEN=...` in `host/.env`
- firmware: `#define AGENT_DEVICE_TOKEN "..."` in `config.h`

A mismatch shows up as `HTTP 401 Unauthorized` on every device call even though
the board answers on the LAN. Compare the two values without printing either:

```python
import hashlib, re
from pathlib import Path

def env_value(text, key):
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k.strip() == key:
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            return v
    return ""

def define_value(text, key):
    m = re.search(r'^\s*#define\s+' + re.escape(key) + r'\s+"([^"]*)"', text, re.M)
    return m.group(1) if m else ""

host = env_value(Path("host/.env").read_text(), "PAROCLAW_DEVICE_TOKEN")
fw = define_value(Path("firmware/config.h").read_text(), "AGENT_DEVICE_TOKEN")
print(len(host), hashlib.sha256(host.encode()).hexdigest()[:8])
print(len(fw), hashlib.sha256(fw.encode()).hexdigest()[:8])
print("match:", host == fw)
```

If they differ, change the firmware `config.h` token to the host value, rebuild,
and flash through the normal approval flow. After flashing, restart the host so
its startup probe records `body.firmware_tools`; that observation is what exposes
`i2c_read_register` and `i2c_dump`. A bare `python3 -c "import app"` does **not**
load `.env`, so it will send an empty token and report a false 401 — test auth
through `./run.sh` or the live `/api/health` endpoint instead.

### 16.5 Deployment shape used during development

| Role | Address |
|---|---|
| Body | `192.168.0.226` |
| Eye | `192.168.0.181` |
| PC host | `192.168.0.240` (host app on 8000, Vision Lab on 8765 loopback) |
| Laptop | `192.168.0.210` (development, eye firmware source) |

---

## 17. Verification

Tests in `ParoClaw/host/tests/`:

| Test | Covers |
|---|---|
| `test_world_camera.py` | World seeding, observation provenance, absent-hardware pruning, camera ingest, provider image handling |
| `test_turn_camera.py` | Camera tool wiring into a turn, scene recording |
| `test_camera_freshness.py` | Stale-scene invalidation, frame-ID matching, boilerplate/meta rejection, duplicate-capture dedup |
| `test_discovery.py` | Catalog mirror vs firmware, candidate ranking, ID confirmation, scan/read ingestion, device profiles, firmware tool gating |
| `test_reflect.py` | Lesson distillation and prompt injection |

Live checks used during development:

- `GET /api/world` shows body statuses, LoRa register values, no sensor observations,
  and zero stale entities.
- `GET /api/health` shows LLM and device reachability.
- A chat turn with a camera snapshot returns a description and a verification verdict.
- A second snapshot turn describes the new frame, and an injected stale scene is ignored.
- A read probe against an empty I²C address reports an honest short read/no-ACK.
- `/api/health` reports the firmware tool list, and the host exposes 33 tools once
  `i2c_read_register`/`i2c_dump` are advertised.
- A rejected tool call produces a lesson that appears in the next turn's prompt.

---

## 18. Summary

ParoClaw is three cooperating systems: a microcontroller body, a camera eye, and a host
nervous system. The host runs a bounded tool loop over 33 tools, keeps a formal SQLite
self-model and world state, records every outcome, distils lessons, and verifies
physical actions with read-back or the camera. Irreversible actions — library installs,
firmware edits, compiles, OTA — are proposed by the agent and approved by a human.

Hardware discovery currently works for I²C: scan addresses, match the catalog, verify
with documented ID registers, and report confirmed vs candidate with a library hint. The
designed extension turns that into a full pipeline: identify unknown addresses with
bounded evidence and external search, persist a device profile, resolve a driver
library, and reuse the result across boots — read-only by default, identity only with
evidence, and every irreversible step behind approval.
