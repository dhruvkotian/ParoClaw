/**
 * ParoClaw LLM gateway — a thin, authenticated egress proxy.
 *
 * The home host keeps the tool loop and device credentials. This Worker only
 * forwards chat/completions requests to one upstream OpenAI-compatible provider
 * so the provider key never lives on the home machine, models are allowlisted,
 * and request volume is capped.
 *
 * It deliberately does NOT expose the ESP32 device API. Keep device control on
 * the LAN (or behind Cloudflare Access + a Tunnel, never a bare Worker route).
 */

const MAX_DEFAULT = 65536;
const RATE_LIMIT = 30;
const RATE_WINDOW_MS = 60_000;

export class RateLimiter {
  constructor(state) {
    this.state = state;
  }

  async fetch(request) {
    const { limit, windowMs } = await request.json();
    const now = Date.now();
    let bucket = await this.state.storage.get("bucket");
    if (!bucket || now - bucket.start >= windowMs) {
      bucket = { start: now, count: 0 };
    }
    bucket.count += 1;
    await this.state.storage.put("bucket", bucket);
    return Response.json({
      allowed: bucket.count <= limit,
      remaining: Math.max(0, limit - bucket.count),
      reset: bucket.start + windowMs,
    });
  }
}

function json(value, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(value), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      ...extraHeaders,
    },
  });
}

function corsHeaders(request, env) {
  const allowed = (env.ALLOWED_ORIGIN || "").trim();
  const origin = request.headers.get("origin") || "";
  if (!allowed || !origin || origin !== allowed) return {};
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "POST, GET, OPTIONS",
    "access-control-allow-headers": "authorization, content-type",
    "access-control-max-age": "600",
    vary: "origin",
  };
}

async function tokenMatches(provided, expected) {
  if (!provided || !expected) return false;
  const encoder = new TextEncoder();
  const a = encoder.encode(provided);
  const b = encoder.encode(expected);
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i += 1) diff |= a[i] ^ b[i];
  return diff === 0;
}

function bearer(request) {
  const header = request.headers.get("authorization") || "";
  return header.startsWith("Bearer ") ? header.slice(7) : "";
}

function models(env) {
  return (env.ALLOWED_MODELS || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

async function checkRateLimit(env, token) {
  const binding = env.RATE_LIMITER;
  if (!binding) return { allowed: true, disabled: true };
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(token));
  const key = [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
  const id = binding.idFromName(key);
  const response = await binding.get(id).fetch("https://rate-limit.internal/check", {
    method: "POST",
    body: JSON.stringify({ limit: RATE_LIMIT, windowMs: RATE_WINDOW_MS }),
  });
  return response.json();
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const cors = corsHeaders(request, env);

    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: cors });
    }

    if (url.pathname === "/health") {
      return json({ ok: true, service: "paroclaw-llm-gateway", models: models(env).length });
    }

    if (url.pathname !== "/v1/chat/completions" && url.pathname !== "/v1/models") {
      return json({ error: "not_found" }, 404, cors);
    }

    if (!(await tokenMatches(bearer(request), env.GATEWAY_TOKEN))) {
      return json({ error: "unauthorized" }, 401, { ...cors, "www-authenticate": "Bearer" });
    }

    if (url.pathname === "/v1/models") {
      return json({ object: "list", data: models(env).map((id) => ({ id, object: "model", owned_by: "paroclaw-gateway" })) }, 200, cors);
    }

    if (request.method !== "POST") {
      return json({ error: "method_not_allowed" }, 405, cors);
    }

    const allowedModels = models(env);
    if (!allowedModels.length) {
      return json({ error: "gateway_misconfigured", detail: "ALLOWED_MODELS is empty" }, 503, cors);
    }
    if (!env.UPSTREAM_BASE || !env.UPSTREAM_API_KEY) {
      return json({ error: "gateway_misconfigured", detail: "UPSTREAM_BASE or UPSTREAM_API_KEY missing" }, 503, cors);
    }

    const limit = await checkRateLimit(env, bearer(request));
    if (!limit.allowed) {
      return json({ error: "rate_limited", reset: limit.reset }, 429, {
        ...cors,
        "retry-after": String(Math.max(1, Math.ceil((limit.reset - Date.now()) / 1000))),
      });
    }

    const maxBody = Number(env.MAX_BODY_BYTES || MAX_DEFAULT);
    const declared = Number(request.headers.get("content-length") || "0");
    if (declared > maxBody) {
      return json({ error: "payload_too_large" }, 413, cors);
    }

    let body;
    try {
      const text = await request.text();
      if (text.length > maxBody) return json({ error: "payload_too_large" }, 413, cors);
      body = JSON.parse(text);
    } catch {
      return json({ error: "invalid_json" }, 400, cors);
    }
    if (!body || typeof body !== "object" || Array.isArray(body)) {
      return json({ error: "invalid_body" }, 400, cors);
    }

    const model = String(body.model || "");
    if (!allowedModels.includes(model)) {
      return json({ error: "model_not_allowed", allowed: allowedModels }, 403, cors);
    }

    // Force the upstream model and keep the response bounded. Everything else
    // (messages, tools, tool_choice, temperature) passes through unchanged.
    body.model = model;
    if (Number(body.max_tokens) > 4096 || body.max_tokens == null) body.max_tokens = 1024;
    body.stream = body.stream === true;

    const base = env.UPSTREAM_BASE.replace(/\/+$/, "");
    const upstreamUrl = base.endsWith("/v1") ? `${base}/chat/completions` : `${base}/v1/chat/completions`;

    let upstream;
    try {
      upstream = await fetch(upstreamUrl, {
        method: "POST",
        headers: {
          "content-type": "application/json",
          accept: body.stream ? "text/event-stream" : "application/json",
          authorization: `Bearer ${env.UPSTREAM_API_KEY}`,
          "user-agent": "ParoClaw-Gateway/0.1",
        },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(120_000),
      });
    } catch (error) {
      return json({ error: "upstream_unreachable", detail: String(error).slice(0, 200) }, 502, cors);
    }

    const headers = new Headers(cors);
    headers.set("cache-control", "no-store");
    headers.set("x-content-type-options", "nosniff");
    if (limit.disabled) headers.set("x-paroclaw-rate-limit", "disabled");
    const contentType = upstream.headers.get("content-type");
    if (contentType) headers.set("content-type", contentType);

    // Stream SSE through untouched; buffer JSON to keep the size bounded.
    if (body.stream && upstream.body) {
      return new Response(upstream.body, { status: upstream.status, headers });
    }
    const text = await upstream.text();
    return new Response(text.slice(0, 2 * 1024 * 1024), {
      status: upstream.status,
      headers,
    });
  },
};
