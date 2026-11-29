# Local inference backend

Status: optional adapter, v0.6.1 or later of the ESP32-S3 LLM Runtime.

ParoClaw normally sends chat turns to Ollama or an OpenAI-compatible endpoint.
This adapter adds a third path: the ESP32-S3 runs the model itself through the
ESP32-S3 LLM Runtime, with no WiFi and no host. It is a component, not a change
to the existing chat loop.

## What it uses

`src/ParoclawLocalBackend.h` includes only `<LlmBackend.h>` from the runtime.
It never includes `LlmRuntime.h`, `LlmService.h` or an engine header, so the
same adapter works with the local worker, a remote backend or a test double.

The include is guarded with `__has_include`. A ParoClaw build without the
runtime library still compiles; `PAROCLAW_HAS_LOCAL_LLM` is simply undefined.

## Install the runtime

Install `ESP32-S3 LLM Runtime` v0.6.1 or later from Arduino Library Manager, or
place a clone in the Arduino libraries folder. Do not use v0.6.0: it can accept a
serving request and never finish it. The runtime supplies `LlmBackend.h` and the
local worker, `LlmService`.

ParoClaw does not declare the runtime in `library.properties`: the adapter is
optional, and a mandatory dependency would break existing installs.

## Wire it in a sketch

```cpp
#include <LlmService.h>
#include <ParoclawLocalBackend.h>

LlmService service;
ParoclawLocalBackend local(service);

void setup() {
  LlmService::Config cfg;
  cfg.runtime.modelPath = "/sdcard/models/default.m8";
  cfg.queueDepth = 4;
  if (!service.begin(cfg)) {        // local.begin() would use the defaults
    return;
  }

  String answer;
  if (local.complete("Describe the board in one sentence.", 32, answer)) {
    Serial.println(answer);
  } else {
    Serial.printf("local generation failed: %s\n", local.lastResultName());
  }
}
```

`begin()` on `ParoclawLocalBackend` has no arguments and calls the backend's
`begin()`. Configure the model through `LlmService::Config` and call
`service.begin(cfg)` directly, as above, when you need non-default settings.

## Ownership and threading

- The backend is borrowed and must outlive the adapter.
- `complete()` blocks the calling task, normally the Arduino `loopTask`.
  The worker task runs generation, so the caller may service other work only
  if it does not call `complete()` from the task that must stay responsive.
- On a wait timeout the adapter cancels and waits for the terminal result
  before it returns, so the stack sink is never left behind.
- `complete()` clears the output `String` before it submits.
- A cancel or timeout clears the runtime context; the next prompt starts
  clean. A successful prompt keeps the prefix for reuse.

## What stays in ParoClaw

- Prompt construction, chat templates, history and the tool schema.
- Tool-call parsing and execution, allowlists and approval gates.
- Persistent memory and the event log.

The runtime generates tokens only. It does not know ParoClaw's tools, does not
parse JSON for you and ships no chat template. A local model must carry its own
tokenizer and must have been trained or prompted for the format you use.

## What this does not do

- It does not replace the Ollama chat loop automatically. Tool calling with a
  local model needs a model that emits the tool JSON the loop expects, and the
  current host loop runs on the PC. That integration is a separate change.
- It does not add a network inference endpoint. Serving is in-process.
- It does not batch requests. One worker, one active context.

## Test plan

- Compile a sketch with and without the runtime installed: the adapter must
  build in both cases.
- On the board, check that `complete()` returns `ok`, that a 1 ms budget
  returns `timeout`, and that an immediate cancel returns `cancelled`.
- Record time to first token and tokens per second for the model used, and add
  the numbers to the release notes rather than guessing.
