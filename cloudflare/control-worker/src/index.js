// X AI control Worker (scaffold).
//
// One small Worker in front of Workers AI:
//
//   GET  /health                    public, minimal, no secrets, no model list
//   GET  /v1/models                 API token, OpenAI-shaped model list
//   POST /v1/chat/completions       API token, OpenAI-shaped chat (stream or not)
//   GET  /control/status            control token, redacted configuration summary
//   GET  /control/models            control token, the model allowlist
//   POST /control/validate-model    control token, is this model allowed?
//
// Rules this file keeps:
//   * Fail closed. No API_TOKEN means no chat; no CONTROL_TOKEN means no
//     control surface. A placeholder token outside mock mode is treated as
//     "not configured", never as a real credential.
//   * Two tokens, two jobs. The API token the Python server holds cannot read
//     the control surface, and the control token is never needed by chat.
//   * Only allowlisted models run. The allowlist is configuration, so adding
//     a model is a deploy-time decision, not something a request can ask for.
//   * MOCK_AI=1 answers locally with a deterministic fake and never calls the
//     AI binding, so the whole surface can be exercised with no Cloudflare
//     account and no real key. Mock replies are labelled as mock.
//   * Nothing secret and no message content is logged or echoed in errors.

const VERSION = "0.1.0";
const FALLBACK_MODEL = "@cf/meta/llama-3.1-8b-instruct";
const PLACEHOLDER_PREFIX = "change-me";

// ------------------------------------------------------------------ helpers
export function parseList(value) {
  if (Array.isArray(value)) {
    return value.map((item) => String(item).trim()).filter(Boolean);
  }
  return String(value || "")
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

function positiveInt(value, fallback, cap) {
  const parsed = Number.parseInt(String(value ?? ""), 10);
  if (!Number.isFinite(parsed) || parsed <= 0) return fallback;
  return cap ? Math.min(parsed, cap) : parsed;
}

export function isMock(env) {
  return String(env?.MOCK_AI || "").trim() === "1";
}

export function defaultModel(env) {
  return String(env?.DEFAULT_MODEL || "").trim() || FALLBACK_MODEL;
}

export function allowedModels(env) {
  const listed = parseList(env?.ALLOWED_MODELS);
  return listed.length ? listed : [defaultModel(env)];
}

function jsonResponse(body, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      ...extraHeaders,
    },
  });
}

function errorResponse(status, message, type, code, extraHeaders = {}) {
  return jsonResponse(
    { error: { message, type, code: code || type } },
    status,
    extraHeaders,
  );
}

function corsHeaders(request, env) {
  const origin = request.headers.get("origin") || "";
  if (!origin) return {};
  const allowed = parseList(env?.ALLOWED_ORIGINS);
  if (!allowed.includes(origin)) return {};
  return {
    "access-control-allow-origin": origin,
    "access-control-allow-methods": "GET, POST, OPTIONS",
    "access-control-allow-headers": "authorization, content-type, x-api-key",
    "access-control-max-age": "600",
    vary: "Origin",
  };
}

// --------------------------------------------------------------------- auth
async function sha256(text) {
  const digest = await crypto.subtle.digest(
    "SHA-256",
    new TextEncoder().encode(String(text)),
  );
  return new Uint8Array(digest);
}

// Compare digests, not the tokens themselves, so the comparison does not
// short-circuit on the first differing character of a secret.
export async function tokenMatches(provided, expected) {
  if (!provided || !expected) return false;
  const [a, b] = await Promise.all([sha256(provided), sha256(expected)]);
  let diff = a.length ^ b.length;
  for (let i = 0; i < Math.min(a.length, b.length); i += 1) {
    diff |= a[i] ^ b[i];
  }
  return diff === 0;
}

function providedToken(request) {
  const authorization = request.headers.get("authorization") || "";
  const bearer = authorization.match(/^Bearer\s+(.+)$/i);
  if (bearer) return bearer[1].trim();
  return (request.headers.get("x-api-key") || "").trim();
}

// Returns null when the request may proceed, or the refusal Response.
async function requireAuth(request, env, kind, headers) {
  const expected = String(
    (kind === "control" ? env?.CONTROL_TOKEN : env?.API_TOKEN) || "",
  ).trim();
  const placeholder = expected.startsWith(PLACEHOLDER_PREFIX);
  if (!expected || (placeholder && !isMock(env))) {
    return errorResponse(
      503,
      kind === "control"
        ? "Control surface is not configured."
        : "API authentication is not configured.",
      "server_error",
      "auth_not_configured",
      headers,
    );
  }
  if (!(await tokenMatches(providedToken(request), expected))) {
    return errorResponse(
      401,
      "A valid bearer token is required.",
      "authentication_error",
      "invalid_api_key",
      { ...headers, "www-authenticate": "Bearer" },
    );
  }
  return null;
}

function clientIp(request) {
  const connecting = request.headers.get("cf-connecting-ip");
  if (connecting) return connecting.trim();
  const forwarded = request.headers.get("x-forwarded-for") || "";
  return forwarded.split(",")[0].trim();
}

// Optional IP allowlist for chat/models/control. /health stays reachable so
// an uptime check does not need to be allowlisted to learn the Worker is up.
// When ALLOWED_IPS is empty there is no IP restriction (the token still is).
function ipRefusal(request, env, headers) {
  const allowed = parseList(env?.ALLOWED_IPS);
  if (!allowed.length) return null;
  if (allowed.includes(clientIp(request))) return null;
  return errorResponse(
    403,
    "This client address is not allowlisted.",
    "permission_error",
    "ip_not_allowlisted",
    headers,
  );
}

// ------------------------------------------------------------------ mock AI
// A deterministic stand-in with the same call shape as the Workers AI
// binding, including its SSE stream format (data: {"response": "..."}), so
// local development and tests exercise the real translation code paths.
export function createMockAI() {
  return {
    async run(model, input = {}) {
      const messages = Array.isArray(input.messages) ? input.messages : [];
      const lastUser = [...messages].reverse().find((m) => m?.role === "user");
      const prompt = String(lastUser?.content || "").trim().slice(0, 200);
      const text = prompt
        ? `[mock] دي إجابة تجريبية محلية من غير أي نموذج حقيقي. سؤالك كان: ${prompt}`
        : "[mock] دي إجابة تجريبية محلية من غير أي نموذج حقيقي.";
      if (!input.stream) {
        return { response: text, mock: true, model };
      }
      const encoder = new TextEncoder();
      const pieces = text.split(/(?<=\s)/);
      return new ReadableStream({
        start(controller) {
          for (const piece of pieces) {
            controller.enqueue(
              encoder.encode(`data: ${JSON.stringify({ response: piece })}\n\n`),
            );
          }
          controller.enqueue(encoder.encode("data: [DONE]\n\n"));
          controller.close();
        },
      });
    },
  };
}

async function runAI(env, model, input) {
  if (isMock(env)) return createMockAI().run(model, input);
  return env.AI.run(model, input);
}

function extractText(result) {
  if (!result || typeof result !== "object") return "";
  if (typeof result.response === "string") return result.response;
  const choice = Array.isArray(result.choices) ? result.choices[0] : null;
  const content = choice?.message?.content ?? choice?.text;
  if (typeof content === "string") return content;
  if (typeof result.text === "string") return result.text;
  return "";
}

// -------------------------------------------------------------------- chat
function normalizeMessages(raw, env) {
  const maxMessages = positiveInt(env?.MAX_MESSAGES, 64, 512);
  const maxChars = positiveInt(env?.MAX_INPUT_CHARS, 32000, 500000);
  if (!Array.isArray(raw) || raw.length === 0) {
    return { error: "messages must be a non-empty array." };
  }
  if (raw.length > maxMessages) {
    return { error: `messages may contain at most ${maxMessages} items.` };
  }
  const messages = [];
  let total = 0;
  for (const item of raw) {
    const role = String(item?.role || "").trim().toLowerCase();
    if (!["system", "user", "assistant"].includes(role)) {
      return { error: "each message role must be system, user or assistant." };
    }
    let content = item?.content;
    if (Array.isArray(content)) {
      content = content
        .filter((part) => part && (part.type === "text" || part.type == null))
        .map((part) => String(part.text || ""))
        .join("");
    }
    if (typeof content !== "string") {
      return { error: "each message content must be text." };
    }
    total += content.length;
    if (total > maxChars) {
      return { error: `messages exceed the ${maxChars} character limit.` };
    }
    messages.push({ role, content });
  }
  return { messages };
}

function completionId() {
  return `chatcmpl-${crypto.randomUUID()}`;
}

function sseChunk(id, model, delta, finishReason) {
  const chunk = {
    id,
    object: "chat.completion.chunk",
    created: Math.floor(Date.now() / 1000),
    model,
    choices: [{ index: 0, delta, finish_reason: finishReason }],
  };
  return `data: ${JSON.stringify(chunk)}\n\n`;
}

// Translate the Workers AI stream (data: {"response": "..."}) into OpenAI
// chat-completion chunks (data: {"choices":[{"delta":{"content":...}}]}),
// which is the shape the Python provider already parses for every other
// OpenAI-wire provider.
function openAIStream(upstream, model) {
  const id = completionId();
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  let buffer = "";
  let sentRole = false;

  const emitPiece = (controller, piece) => {
    if (!piece) return;
    if (!sentRole) {
      sentRole = true;
      controller.enqueue(
        encoder.encode(sseChunk(id, model, { role: "assistant", content: "" }, null)),
      );
    }
    controller.enqueue(
      encoder.encode(sseChunk(id, model, { content: piece }, null)),
    );
  };

  const emitLine = (controller, line) => {
    const trimmed = line.trim();
    if (!trimmed.startsWith("data:")) return;
    const payload = trimmed.slice("data:".length).trim();
    if (!payload || payload === "[DONE]") return;
    try {
      const data = JSON.parse(payload);
      emitPiece(controller, extractText(data) || String(data.response || ""));
    } catch {
      // A malformed upstream line is dropped, never forwarded raw: the
      // client contract is OpenAI chunks only.
    }
  };

  return new ReadableStream({
    async start(controller) {
      const reader = upstream.getReader();
      try {
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });
          const lines = buffer.split("\n");
          buffer = lines.pop() || "";
          for (const line of lines) emitLine(controller, line);
        }
        buffer += decoder.decode();
        if (buffer.trim()) emitLine(controller, buffer);
        if (!sentRole) emitPiece(controller, " ");
        controller.enqueue(
          encoder.encode(sseChunk(id, model, {}, "stop")),
        );
        controller.enqueue(encoder.encode("data: [DONE]\n\n"));
        controller.close();
      } catch (error) {
        controller.error(error);
      }
    },
  });
}

async function handleChat(request, env, headers) {
  const maxBody = positiveInt(env?.MAX_BODY_BYTES, 262144, 5000000);
  const declared = Number.parseInt(request.headers.get("content-length") || "0", 10);
  if (declared > maxBody) {
    return errorResponse(413, "Request body is too large.", "invalid_request_error", "body_too_large", headers);
  }
  let body;
  try {
    body = await request.json();
  } catch {
    return errorResponse(400, "Request body must be JSON.", "invalid_request_error", "invalid_json", headers);
  }

  const model = String(body?.model || "").trim() || defaultModel(env);
  if (!allowedModels(env).includes(model)) {
    return errorResponse(
      404,
      "The requested model is not allowlisted on this Worker.",
      "invalid_request_error",
      "model_not_found",
      headers,
    );
  }
  const normalized = normalizeMessages(body?.messages, env);
  if (normalized.error) {
    return errorResponse(400, normalized.error, "invalid_request_error", "invalid_messages", headers);
  }
  if (!isMock(env) && typeof env?.AI?.run !== "function") {
    return errorResponse(
      503,
      "Workers AI binding is not configured and mock mode is off.",
      "server_error",
      "ai_not_configured",
      headers,
    );
  }

  const maxTokensCap = positiveInt(env?.MAX_TOKENS_CAP, 1024, 32768);
  const requestedTokens = positiveInt(body?.max_tokens, maxTokensCap, maxTokensCap);
  const input = {
    messages: normalized.messages,
    max_tokens: requestedTokens,
  };
  // Workers AI text models take temperature in [0, 1]; an OpenAI client may
  // send up to 2, so clamp instead of forwarding a value the model refuses.
  if (body?.temperature != null && Number.isFinite(Number(body.temperature))) {
    input.temperature = Math.min(1, Math.max(0, Number(body.temperature)));
  }
  if (body?.top_p != null && Number.isFinite(Number(body.top_p))) {
    input.top_p = Math.min(1, Math.max(0, Number(body.top_p)));
  }

  const stream = body?.stream === true;
  let result;
  try {
    result = await runAI(env, model, { ...input, stream });
  } catch {
    // The upstream error can echo request details; it is not forwarded.
    return errorResponse(
      502,
      "Workers AI did not answer. Try again shortly.",
      "server_error",
      "upstream_error",
      headers,
    );
  }

  if (stream) {
    if (!result || typeof result.getReader !== "function") {
      return errorResponse(502, "Workers AI did not return a stream.", "server_error", "upstream_error", headers);
    }
    return new Response(openAIStream(result, model), {
      status: 200,
      headers: {
        "content-type": "text/event-stream; charset=utf-8",
        "cache-control": "no-store",
        "x-content-type-options": "nosniff",
        ...headers,
      },
    });
  }

  const text = extractText(result);
  if (!text) {
    return errorResponse(502, "Workers AI returned an empty answer.", "server_error", "empty_response", headers);
  }
  const completion = {
    id: completionId(),
    object: "chat.completion",
    created: Math.floor(Date.now() / 1000),
    model,
    choices: [
      {
        index: 0,
        message: { role: "assistant", content: text },
        finish_reason: "stop",
      },
    ],
  };
  // Usage is reported only when the model actually reported it; invented
  // token counts would look precise and mean nothing.
  if (result && typeof result === "object" && result.usage) {
    completion.usage = result.usage;
  }
  return jsonResponse(completion, 200, headers);
}

function handleModels(env, headers) {
  return jsonResponse(
    {
      object: "list",
      data: allowedModels(env).map((id) => ({
        id,
        object: "model",
        created: 0,
        owned_by: "cloudflare-workers-ai",
      })),
    },
    200,
    headers,
  );
}

// ------------------------------------------------------------------ routing
export async function handleRequest(request, env = {}) {
  const url = new URL(request.url);
  const path = url.pathname.replace(/\/+$/, "") || "/";
  const method = request.method.toUpperCase();
  const cors = corsHeaders(request, env);

  try {
    if (method === "OPTIONS") {
      if (request.headers.get("origin") && !cors["access-control-allow-origin"]) {
        return errorResponse(403, "Origin is not allowlisted.", "permission_error", "origin_not_allowlisted");
      }
      return new Response(null, { status: 204, headers: cors });
    }

    if (path === "/" || path === "/health") {
      if (method !== "GET") {
        return errorResponse(405, "Method not allowed.", "invalid_request_error", "method_not_allowed", cors);
      }
      // Public and minimal on purpose: uptime checks learn the Worker is
      // alive and whether it is mocking, nothing about tokens or models.
      return jsonResponse(
        {
          ok: true,
          service: "x-ai-control-worker",
          version: VERSION,
          mock: isMock(env),
        },
        200,
        cors,
      );
    }

    const isChat = path === "/v1/chat/completions" || path === "/chat/completions";
    const isModels = path === "/v1/models" || path === "/models";
    const isControl = path.startsWith("/control/");

    if (!isChat && !isModels && !isControl) {
      return errorResponse(404, "Not found.", "invalid_request_error", "not_found", cors);
    }

    const ipDenied = ipRefusal(request, env, cors);
    if (ipDenied) return ipDenied;

    const authDenied = await requireAuth(
      request,
      env,
      isControl ? "control" : "api",
      cors,
    );
    if (authDenied) return authDenied;

    if (isChat) {
      if (method !== "POST") {
        return errorResponse(405, "Method not allowed.", "invalid_request_error", "method_not_allowed", cors);
      }
      return handleChat(request, env, cors);
    }
    if (isModels) {
      if (method !== "GET") {
        return errorResponse(405, "Method not allowed.", "invalid_request_error", "method_not_allowed", cors);
      }
      return handleModels(env, cors);
    }

    // Control surface: redacted status only. Token values, message content
    // and upstream errors never appear here.
    if (path === "/control/status" && method === "GET") {
      return jsonResponse(
        {
          ok: true,
          service: "x-ai-control-worker",
          version: VERSION,
          mock: isMock(env),
          ai_binding: typeof env?.AI?.run === "function",
          api_auth_configured: Boolean(String(env?.API_TOKEN || "").trim()),
          control_auth_configured: Boolean(String(env?.CONTROL_TOKEN || "").trim()),
          default_model: defaultModel(env),
          allowed_models: allowedModels(env),
          ip_allowlist_enabled: parseList(env?.ALLOWED_IPS).length > 0,
          origin_allowlist_enabled: parseList(env?.ALLOWED_ORIGINS).length > 0,
          limits: {
            max_messages: positiveInt(env?.MAX_MESSAGES, 64, 512),
            max_input_chars: positiveInt(env?.MAX_INPUT_CHARS, 32000, 500000),
            max_tokens_cap: positiveInt(env?.MAX_TOKENS_CAP, 1024, 32768),
            max_body_bytes: positiveInt(env?.MAX_BODY_BYTES, 262144, 5000000),
          },
        },
        200,
        cors,
      );
    }
    if (path === "/control/models" && method === "GET") {
      return jsonResponse(
        { default_model: defaultModel(env), allowed_models: allowedModels(env) },
        200,
        cors,
      );
    }
    if (path === "/control/validate-model" && method === "POST") {
      let body;
      try {
        body = await request.json();
      } catch {
        return errorResponse(400, "Request body must be JSON.", "invalid_request_error", "invalid_json", cors);
      }
      const model = String(body?.model || "").trim();
      return jsonResponse(
        { model, allowed: Boolean(model) && allowedModels(env).includes(model) },
        200,
        cors,
      );
    }
    return errorResponse(404, "Not found.", "invalid_request_error", "not_found", cors);
  } catch {
    return errorResponse(500, "Internal error.", "server_error", "internal_error", cors);
  }
}

export default {
  fetch(request, env) {
    return handleRequest(request, env);
  },
};
