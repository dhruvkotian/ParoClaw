# ParoClaw LLM gateway (Cloudflare Worker)

A deliberately small egress proxy between the ParoClaw host app and a remote
OpenAI-compatible provider.

```
Browser ──LAN──> ParoClaw host (tool loop, device token, approvals)
                        │
                        │  HTTPS + GATEWAY_TOKEN
                        ▼
              Cloudflare Worker (this folder)
                • bearer auth
                • model allowlist
                • 30 req/min per token (optional Durable Object)
                • request size cap
                • provider key stays here
                        │
                        ▼
              OpenRouter / Groq / Together /
              Fireworks / vLLM / LM Studio
```

The Worker never sees the ESP32 token and does not proxy the device API. That
boundary is intentional: device control stays on the LAN.

## Why a Worker instead of calling the provider directly?

| Direct from host | Through this Worker |
|---|---|
| Provider key on the home machine | Key only in Cloudflare secrets |
| Every host can call any model | Model allowlist enforced server-side |
| No central rate/cost guard | Per-token request cap |
| Key rotation means editing `.env` on each host | Rotate one secret |
| Provider URL and errors exposed to the LAN | One stable endpoint for the host |

It is not a privacy improvement. Tool results still leave your LAN. The Worker
only centralises credentials and policy.

## Deploy

```sh
cd ParoClaw/cloudflare/llm-gateway
npm install

npx wrangler login

# Secrets (never put these in wrangler.toml or git)
npx wrangler secret put GATEWAY_TOKEN       # e.g. openssl rand -hex 32
npx wrangler secret put UPSTREAM_API_KEY    # provider key

# Edit [vars] first: UPSTREAM_BASE, ALLOWED_MODELS
npx wrangler deploy
```

Test:

```sh
curl -s https://paroclaw-llm-gateway.<account>.workers.dev/health
curl -s https://paroclaw-llm-gateway.<account>.workers.dev/v1/models \
  -H "Authorization: Bearer $GATEWAY_TOKEN"
```

## Point the host at it

```sh
PAROCLAW_LLM_PROVIDER=openai
PAROCLAW_LLM_BASE_URL=https://paroclaw-llm-gateway.<account>.workers.dev/v1
PAROCLAW_LLM_API_KEY=<GATEWAY_TOKEN>
PAROCLAW_LLM_MODEL=<one of ALLOWED_MODELS>
PAROCLAW_LLM_REDACT=1
# Optional: withhold selected tool results from the remote model
PAROCLAW_CLOUD_BLOCK_TOOLS=read_firmware_source
```

The host still uses the same 22 tools, the same approval queue, and the same
prompts. Only the inference transport changes.

### Without a Worker

The adapter also talks directly to any OpenAI-compatible endpoint:

```sh
# Groq
PAROCLAW_LLM_PROVIDER=openai
PAROCLAW_LLM_BASE_URL=https://api.groq.com/openai/v1
PAROCLAW_LLM_MODEL=llama-3.3-70b-versatile
PAROCLAW_LLM_API_KEY=gsk_...

# OpenRouter
PAROCLAW_LLM_BASE_URL=https://openrouter.ai/api/v1
PAROCLAW_LLM_MODEL=google/gemini-2.5-flash

# Local OpenAI-compatible server (no cloud at all)
PAROCLAW_LLM_BASE_URL=http://192.168.0.240:1234/v1
PAROCLAW_LLM_MODEL=qwen2.5-7b-instruct
```

## Worker configuration

| Name | Type | Purpose |
|---|---|---|
| `GATEWAY_TOKEN` | secret | Bearer token the host must present |
| `UPSTREAM_API_KEY` | secret | Provider key; never returned to the host |
| `UPSTREAM_BASE` | var | e.g. `https://openrouter.ai/api/v1` |
| `ALLOWED_MODELS` | var | Comma-separated exact model IDs. Empty means reject all |
| `ALLOWED_ORIGIN` | var | Optional browser origin; empty disables CORS |
| `MAX_BODY_BYTES` | var | Request cap, default 64 KiB |
| `RATE_LIMITER` | DO binding | Optional 30 req/min per gateway token |

## Security notes

- Use a **separate** gateway token from `PAROCLAW_WEB_PASSWORD` and
  `PAROCLAW_DEVICE_TOKEN`.
- Rotate `GATEWAY_TOKEN` if a laptop is lost; no firmware change is needed.
- Keep `ALLOWED_ORIGIN` empty unless a browser calls the Worker directly.
- Do not add a route that forwards to the ESP32. If you need remote UI access,
  use Cloudflare Access in front of the host app, not a public Worker.
- Redaction in `host/llm.py` is regex-based and best-effort. It removes IPv4,
  MAC, bearer-looking strings, and long hex tokens. It cannot make device
  telemetry anonymous.
- The Worker caps `max_tokens` at 4096 and defaults to 1024 to limit cost.
- Never log request bodies; the Worker only returns status codes.

## Optional: remote UI with Cloudflare Tunnel

If you want the chat UI outside the LAN, tunnel the **host app**, not the ESP32:

```sh
cloudflared tunnel --url http://127.0.0.1:8000
```

Then put Cloudflare Access (email/OTP or SSO) in front of that hostname and keep
the app's own password. The ESP32's `/api/v1/*` endpoints should remain
LAN-only; exposing them would put GPIO and OTA behind a single bearer token on
the public internet.
