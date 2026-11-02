# Paroclaw architecture

```text
Serial Monitor
     |
     v
Paroclaw::loop()
     |
     v
Bounded conversation context (RAM)
     |
     v
HTTP POST to local Ollama /api/chat
     |
     +---- ordinary answer ------------------------------+
     |                                                   |
     +---- tool_calls -> firmware allowlist -> ESP32 IO  |
                          |                              |
                          v                              |
                    Tool result -------------------------+
                          |
                          v
                 Ollama final response
                          |
                          v
                   Serial response

All prompts, final replies, tool calls/results and system events
are optionally appended to LittleFS JSONL event logs.
```

## Runtime boundaries

- The ESP32 firmware implements the available tools. The model cannot send arbitrary C++ for execution.
- The library has a bounded conversation history and tool-call limit per prompt.
- `rgb_off_then_set` is a synchronous sequence with a maximum 5-second off interval.
- A direct live hardware request that receives no hardware tool call triggers one firmware-side retry. If still unfulfilled, the firmware suppresses an unverified answer.
- If a hardware tool has run and Gemma returns empty final content, the firmware constructs a fallback from the actual tool result strings. It does not make another tool-enabled model request, so it will not repeat the physical action merely to obtain prose.
- Persistent memory uses `/agent_log.jsonl` and `/agent_log_old.jsonl`; logging is bounded and the filesystem is never automatically formatted.

## First release scope

The public API is intentionally small:

- `ParoclawConfig` supplies Wi-Fi credentials, Ollama chat URL and model tag.
- `Paroclaw::begin(config)` starts Serial, initializes the board resources, mounts LittleFS without formatting, and connects Wi-Fi.
- `Paroclaw::loop()` processes serial commands and prompts. Call it continuously.

One `Paroclaw` instance is supported in this release. It owns the serial interaction and the board-level runtime state.
