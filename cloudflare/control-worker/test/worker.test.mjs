// Worker tests with no dependencies and no network: node --test test/
// The mock AI stands in for the Workers AI binding, including its SSE shape.
import assert from "node:assert/strict";
import test from "node:test";

import { handleRequest } from "../src/index.js";

const API_TOKEN = "test-api-token-not-a-real-secret";
const CONTROL_TOKEN = "test-control-token-not-a-real-secret";
const MODEL = "@cf/meta/llama-3.1-8b-instruct";

function env(overrides = {}) {
  return {
    MOCK_AI: "1",
    API_TOKEN,
    CONTROL_TOKEN,
    DEFAULT_MODEL: MODEL,
    ALLOWED_MODELS: MODEL,
    ...overrides,
  };
}

function request(path, { method = "GET", token, body, headers = {} } = {}) {
  return new Request(`http://worker.test${path}`, {
    method,
    headers: {
      ...(token ? { authorization: `Bearer ${token}` } : {}),
      ...(body ? { "content-type": "application/json" } : {}),
      ...headers,
    },
    body: body ? JSON.stringify(body) : undefined,
  });
}

function chatBody(overrides = {}) {
  return {
    model: MODEL,
    messages: [{ role: "user", content: "اهلا" }],
    ...overrides,
  };
}

test("health is public, minimal and leaks no token or model list", async () => {
  const response = await handleRequest(request("/health"), env());
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.ok, true);
  assert.equal(body.mock, true);
  const raw = JSON.stringify(body);
  assert.ok(!raw.includes(API_TOKEN) && !raw.includes(CONTROL_TOKEN));
  assert.ok(!raw.includes(MODEL));
});

test("chat without a token, or with the wrong one, is refused", async () => {
  for (const token of [undefined, "wrong-token-value"]) {
    const response = await handleRequest(
      request("/v1/chat/completions", { method: "POST", token, body: chatBody() }),
      env(),
    );
    assert.equal(response.status, 401);
    const body = await response.json();
    assert.equal(body.error.code, "invalid_api_key");
  }
});

test("chat fails closed when no API token is configured", async () => {
  const response = await handleRequest(
    request("/v1/chat/completions", {
      method: "POST",
      token: API_TOKEN,
      body: chatBody(),
    }),
    env({ API_TOKEN: "" }),
  );
  assert.equal(response.status, 503);
  assert.equal((await response.json()).error.code, "auth_not_configured");
});

test("placeholder tokens are refused outside mock mode", async () => {
  const response = await handleRequest(
    request("/v1/chat/completions", {
      method: "POST",
      token: "change-me-local-api-token",
      body: chatBody(),
    }),
    env({ MOCK_AI: "0", API_TOKEN: "change-me-local-api-token" }),
  );
  assert.equal(response.status, 503);
});

test("mock chat answers in OpenAI shape and is labelled mock", async () => {
  const response = await handleRequest(
    request("/v1/chat/completions", { method: "POST", token: API_TOKEN, body: chatBody() }),
    env(),
  );
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.object, "chat.completion");
  assert.equal(body.model, MODEL);
  assert.equal(body.choices[0].message.role, "assistant");
  assert.match(body.choices[0].message.content, /\[mock\]/);
  assert.equal(body.choices[0].finish_reason, "stop");
});

test("a model outside the allowlist is a 404, not a silent swap", async () => {
  const response = await handleRequest(
    request("/v1/chat/completions", {
      method: "POST",
      token: API_TOKEN,
      body: chatBody({ model: "@cf/someone/else" }),
    }),
    env(),
  );
  assert.equal(response.status, 404);
  assert.equal((await response.json()).error.code, "model_not_found");
});

test("models list needs the API token and shows only the allowlist", async () => {
  const denied = await handleRequest(request("/v1/models"), env());
  assert.equal(denied.status, 401);

  const response = await handleRequest(
    request("/v1/models", { token: API_TOKEN }),
    env(),
  );
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.deepEqual(body.data.map((item) => item.id), [MODEL]);
});

test("control needs its own token; the API token cannot read it", async () => {
  const withApiToken = await handleRequest(
    request("/control/status", { token: API_TOKEN }),
    env(),
  );
  assert.equal(withApiToken.status, 401);

  const response = await handleRequest(
    request("/control/status", { token: CONTROL_TOKEN }),
    env(),
  );
  assert.equal(response.status, 200);
  const body = await response.json();
  assert.equal(body.mock, true);
  assert.equal(body.default_model, MODEL);
  assert.deepEqual(body.allowed_models, [MODEL]);
  const raw = JSON.stringify(body);
  assert.ok(!raw.includes(API_TOKEN) && !raw.includes(CONTROL_TOKEN));
});

test("control validate-model reports allowlist membership", async () => {
  const response = await handleRequest(
    request("/control/validate-model", {
      method: "POST",
      token: CONTROL_TOKEN,
      body: { model: "@cf/someone/else" },
    }),
    env(),
  );
  assert.equal(response.status, 200);
  assert.equal((await response.json()).allowed, false);
});

test("mock streaming is translated to OpenAI SSE chunks ending in [DONE]", async () => {
  const response = await handleRequest(
    request("/v1/chat/completions", {
      method: "POST",
      token: API_TOKEN,
      body: chatBody({ stream: true }),
    }),
    env(),
  );
  assert.equal(response.status, 200);
  assert.match(response.headers.get("content-type"), /text\/event-stream/);
  const raw = await response.text();
  assert.ok(raw.includes('"object":"chat.completion.chunk"'));
  assert.match(raw, /\[mock\]/);
  assert.ok(raw.trimEnd().endsWith("data: [DONE]"));
});

test("IP allowlist blocks chat but not health", async () => {
  const restricted = env({ ALLOWED_IPS: "203.0.113.10" });
  const chat = await handleRequest(
    request("/v1/chat/completions", {
      method: "POST",
      token: API_TOKEN,
      body: chatBody(),
      headers: { "cf-connecting-ip": "198.51.100.7" },
    }),
    restricted,
  );
  assert.equal(chat.status, 403);

  const health = await handleRequest(request("/health"), restricted);
  assert.equal(health.status, 200);
});

test("CORS headers appear only for an allowlisted origin", async () => {
  const withCors = env({ ALLOWED_ORIGINS: "https://example.test" });
  const allowed = await handleRequest(
    request("/health", { headers: { origin: "https://example.test" } }),
    withCors,
  );
  assert.equal(
    allowed.headers.get("access-control-allow-origin"),
    "https://example.test",
  );

  const denied = await handleRequest(
    request("/health", { headers: { origin: "https://evil.test" } }),
    withCors,
  );
  assert.equal(denied.headers.get("access-control-allow-origin"), null);
});

test("invalid messages are a 400 with an OpenAI-shaped error", async () => {
  const response = await handleRequest(
    request("/v1/chat/completions", {
      method: "POST",
      token: API_TOKEN,
      body: { model: MODEL, messages: [{ role: "tool", content: "x" }] },
    }),
    env(),
  );
  assert.equal(response.status, 400);
  assert.equal((await response.json()).error.code, "invalid_messages");
});
