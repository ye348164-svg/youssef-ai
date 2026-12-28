import os
from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int) -> int:
    """Read an int setting without crashing the app on a bad value."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    """Read a float setting without crashing the app on a bad value."""
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _flag_env(name: str) -> bool:
    """Explicit opt-in only: unset/anything else means off."""
    return os.getenv(name, "").strip().lower() in {"1", "true", "yes", "on"}


# Default routing is Cloudflare Workers AI (our control Worker, when its
# address+token+model are configured) then local Ollama. ``auto`` is that
# default; naming a provider here is itself an explicit activation of it.
AI_PROVIDER = os.getenv("AI_PROVIDER", "auto").strip().lower()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.2")
# Keys from the environment, for the setups that already used .env. A key set
# in the interface is read through ``app.keys`` first and wins over these.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
CLOUD_API_KEY = os.getenv("CLOUD_API_KEY", "")
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
# Bearer token for our own Cloudflare control Worker (cloudflare/control-worker).
# This is not a Cloudflare account key: it only proves this server may call
# that Worker, and the Worker holds the Workers AI binding.
CLOUDFLARE_API_TOKEN = os.getenv("CLOUDFLARE_API_TOKEN", "")
DATABASE_PATH = os.getenv("DATABASE_PATH", "data/youssef_ai.db")

# --- Cloud providers: where each one lives, and what it runs -----------------
# The address and the default model of every provider the app knows how to talk
# to. A key is never here: it is read through ``app.keys``, which keeps it out
# of the repository, the APK and every log line.
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
ANTHROPIC_BASE_URL = os.getenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1").rstrip("/")
GEMINI_BASE_URL = os.getenv(
    "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"
).rstrip("/")
# Any endpoint that speaks the OpenAI chat API, on an address the user set.
CLOUD_BASE_URL = os.getenv("CLOUD_BASE_URL", "").rstrip("/")
# Free tiers, no card (docs/free-providers.md). Keys stay server-side in env.
GROQ_BASE_URL = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
# Our Cloudflare control Worker, OpenAI-shaped: the /v1 base of the deployed
# Worker (https://<worker>.workers.dev/v1). Empty means not configured, and
# an unconfigured provider is never contacted. See cloudflare/control-worker.
CLOUDFLARE_BASE_URL = os.getenv("CLOUDFLARE_BASE_URL", "").rstrip("/")
# --- Explicit activation of external services ------------------------------
# Nothing third-party runs by default. Each service below needs its own
# documented opt-in (docs/external-activations.md); merely having a key in
# the environment or saved in Settings is NOT activation for chat routing.
# Cloudflare Workers AI (our Worker) and local Ollama are the only default
# chat providers. A provider named by AI_PROVIDER / the Settings choice /
# AI_FALLBACK_CHAIN is explicitly activated by that naming.
EXTERNAL_PROVIDERS_ENABLED = _flag_env("EXTERNAL_PROVIDERS_ENABLED")
# Granular alternative: EXTERNAL_PROVIDERS=groq,gemini,agnes,magic_hour
EXTERNAL_PROVIDERS = frozenset(
    part.strip().lower()
    for part in os.getenv("EXTERNAL_PROVIDERS", "").split(",") if part.strip()
)
EDGE_TTS_ENABLED = _flag_env("EDGE_TTS_ENABLED")
WEB_ACCESS_ENABLED = _flag_env("WEB_ACCESS_ENABLED")
# Virtual-computer runtime (app.virtual_runtime). Interactive shell and
# the X11/Android processes are operator opt-ins on top of the
# owner-or-local route gate; the software framebuffer itself needs no
# flag because it only renders the caller's own session state.
VIRTUAL_TERMINAL_ENABLED = _flag_env("VIRTUAL_TERMINAL_ENABLED")
VIRTUAL_X11_ENABLED = _flag_env("VIRTUAL_X11_ENABLED")
VIRTUAL_ANDROID_ENABLED = _flag_env("VIRTUAL_ANDROID_ENABLED")
VIRTUAL_BROWSER_ENABLED = _flag_env("VIRTUAL_BROWSER_ENABLED")
VIDEO_PROVIDER_ENABLED = _flag_env("VIDEO_PROVIDER_ENABLED")
SUPABASE_ENABLED = _flag_env("SUPABASE_ENABLED")


def external_service_enabled(name: str) -> bool:
    """True only with EXTERNAL_PROVIDERS_ENABLED=1 or the name listed."""
    return bool(EXTERNAL_PROVIDERS_ENABLED
                or (name or "").strip().lower() in EXTERNAL_PROVIDERS)


# Keyless free fallback (docs/free-providers.md): OFF by default.
# Default routing is Cloudflare/Workers AI (our control Worker) and local
# Ollama only; no third-party external provider is contacted silently.
# Keyed providers run only when the operator explicitly entered a key,
# and the keyless tail only with explicit KEYLESS_FALLBACK_ENABLED=1.
_keyless_raw = os.getenv("KEYLESS_FALLBACK_ENABLED", "").strip()
KEYLESS_FALLBACK_EXPLICIT = bool(_keyless_raw)
KEYLESS_FALLBACK_ENABLED = _keyless_raw.lower() in {"1", "true", "yes", "on"}
KILO_BASE_URL = os.getenv("KILO_BASE_URL", "https://ai-gateway.kilo.ai/api/v1").rstrip("/")
POLLINATIONS_BASE_URL = os.getenv(
    "POLLINATIONS_BASE_URL", "https://text.pollinations.ai"
).rstrip("/")
# A keyless provider gets one bounded try, not the keyed retry budget: its
# free quota is shared per server IP and a retry spends it twice.
KEYLESS_TIMEOUT_SECONDS = max(1, _int_env("KEYLESS_TIMEOUT_SECONDS", 18))

# A default model per provider. It is only a starting point: the interface fills
# a list from the provider's own /models once a key works, because a model name
# that was right when this file was written can be retired by the provider.
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
CLOUD_MODEL = os.getenv("CLOUD_MODEL", "").strip()
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openrouter/free").strip()
CLOUDFLARE_MODEL = os.getenv(
    "CLOUDFLARE_MODEL", "@cf/meta/llama-3.1-8b-instruct"
).strip()
KILO_MODEL = os.getenv("KILO_MODEL", "kilo-auto/free").strip()
POLLINATIONS_MODEL = os.getenv("POLLINATIONS_MODEL", "openai-fast").strip()

# Where the non-secret choice (which provider, which model) is remembered. Next
# to the database, so a restart keeps what the user picked.
PROVIDER_SETTINGS_PATH = os.getenv("PROVIDER_SETTINGS_PATH", "data/provider_settings.json")
# Where the keys are remembered on a computer. Empty means memory only, which is
# what the phone sets: there the key lives in the Android keystore instead.
PROVIDER_KEYS_PATH = os.getenv("PROVIDER_KEYS_PATH", "data/provider_keys.json")
# TLS trusts the CA bundle the interpreter was given. On the phone there is no
# /etc/ssl, so the profile points this at the bundle shipped in the APK.
SSL_CERT_FILE = os.getenv("SSL_CERT_FILE", "")
# How many tokens one answer may take. Anthropic requires the number; the other
# providers accept it as a ceiling, so one setting covers all of them.
PROVIDER_MAX_OUTPUT_TOKENS = max(64, _int_env("PROVIDER_MAX_OUTPUT_TOKENS", 1024))
# Anthropic requires a dated API version with every request; it is not a secret
# and it is not a setting, so it lives here as one constant.
ANTHROPIC_VERSION = os.getenv("ANTHROPIC_VERSION", "2023-06-01")

# --- Phase 2 settings -------------------------------------------------------
# Folder the workspace tools may read and write. Anything outside it is refused.
WORKSPACE_DIR = os.getenv("WORKSPACE_DIR", "workspace")
# Hard cap on how many plan steps one agent run may execute.
# Ten is the ceiling: an environment variable may lower it, never raise it.
AGENT_MAX_STEPS = max(1, min(_int_env("AGENT_MAX_STEPS", 10), 10))
# Nothing may raise that cap from a request: a client cannot buy more autonomy.
MAX_TOOL_OUTPUT_BYTES = max(1024, _int_env("MAX_TOOL_OUTPUT_BYTES", 200_000))
# One tool call may not run longer than this, and only this many may run at once.
TOOL_TIMEOUT_SECONDS = max(1, _int_env("TOOL_TIMEOUT_SECONDS", 15))
TOOL_LONG_TIMEOUT_SECONDS = max(1, _int_env("TOOL_LONG_TIMEOUT_SECONDS", 600))
# How long a worker owns a task before another worker may take it over.
LEASE_TTL_SECONDS = max(5, _int_env("LEASE_TTL_SECONDS", 120))
# A tool that changes something runs in its own process so it can really be
# stopped. Tests may turn this off to exercise the thread path.
ISOLATE_STATE_CHANGING_TOOLS = os.getenv("ISOLATE_STATE_CHANGING_TOOLS", "1").strip() not in {"0", "false", "no"}
# The audit anchor lives outside the database on purpose: a rewrite of the chain
# inside the database then stops matching the head recorded here.
AUDIT_ANCHOR_PATH = os.getenv("AUDIT_ANCHOR_PATH", "data/audit_anchor.jsonl")
# "file" keeps the anchor on this machine; "http" sends it to a store the
# operator controls, which is what makes a rewritten database visible.
ANCHOR_PROVIDER = os.getenv("ANCHOR_PROVIDER", "file")
# Encrypted audit details: off by default so development stays readable.
AUDIT_ENCRYPTION = os.getenv("AUDIT_ENCRYPTION", "off").strip().lower() in {"on", "1", "true", "yes"}
AUDIT_KEY_DB_PATH = os.getenv("AUDIT_KEY_DB_PATH", "data/audit_keys.db")
AUDIT_KEK_PROVIDER = os.getenv("AUDIT_KEK_PROVIDER", "env")
# Destruction is a separate capability with its own credential. The process that
# serves traffic holds the KEK and can encrypt and decrypt, but it is never given
# the destroy credential, so it cannot erase a record even if it is asked to.
AUDIT_DESTROY_CREDENTIAL = os.getenv("AUDIT_DESTROY_CREDENTIAL", "")
# A redaction freezes audit writes across processes. The freeze expires so a
# killed holder cannot block the application forever, and an expired freeze never
# resumes writes by itself: it puts the service into recovery.
AUDIT_FREEZE_TTL_SECONDS = _int_env("AUDIT_FREEZE_TTL_SECONDS", 120)
# Which planner the agent uses: "basic" is the rule-based one, "llm" asks the
# local model and validates its answer. The LLM planner never falls back
# silently: a model that cannot answer fails the task.
AGENT_PLANNER = os.getenv("AGENT_PLANNER", "basic").strip().lower()
# Reaching the server from another device needs a pairing token first. Loopback
# stays the default: LAN mode refuses to start without a token.
AUTH_MODE = os.getenv("AUTH_MODE", "loopback").strip().lower()
AUTH_TOKEN = os.getenv("AUTH_TOKEN", "")
AUTH_SESSION_SECRET = os.getenv("AUTH_SESSION_SECRET", "")
AUTH_SESSION_HOURS = max(1, _int_env("AUTH_SESSION_HOURS", 720))
AUTH_COOKIE_SECURE = os.getenv("AUTH_COOKIE_SECURE", "0").strip() in {"1", "true", "yes"}
# A client that keeps failing is locked out for a while. The count is stored in
# the database, so a restart or a second process does not reset it.
AUTH_MAX_FAILURES = max(1, _int_env("AUTH_MAX_FAILURES", 10))
AUTH_FAILURE_WINDOW_SECONDS = max(1, _int_env("AUTH_FAILURE_WINDOW_SECONDS", 300))
AUTH_LOCKOUT_SECONDS = max(1, _int_env("AUTH_LOCKOUT_SECONDS", 900))

AUDIT_LOCK_PATH = os.getenv("AUDIT_LOCK_PATH", "")
AUDIT_KEK = os.getenv("AUDIT_KEK", "")
AUDIT_KEK_KMS_KEY_ID = os.getenv("AUDIT_KEK_KMS_KEY_ID", "")
AUDIT_KEK_KMS_ENDPOINT = os.getenv("AUDIT_KEK_KMS_ENDPOINT", "")
AUDIT_KEK_KEYRING_ACCOUNT = os.getenv("AUDIT_KEK_KEYRING_ACCOUNT", "kek")
# Fail the audit write when its checkpoint cannot be anchored.
ANCHOR_FAIL_CLOSED = os.getenv("ANCHOR_FAIL_CLOSED", "1").strip() not in {"0", "false", "no"}
# Key used to sign checkpoints. A remote store is useless without it.
# Ed25519 private key file for anchor signatures. Trust comes from the pinned
# fingerprints, not from the store: a key published in the anchor is only
# believed when its fingerprint is listed here (or on the destroy machine, or on
# the operator's paper record).
ANCHOR_SIGNING_KEY_PATH = os.getenv("ANCHOR_SIGNING_KEY_PATH", "")
ANCHOR_TRUSTED_KEY_FINGERPRINTS = os.getenv("ANCHOR_TRUSTED_KEY_FINGERPRINTS", "")
ANCHOR_URL = os.getenv("ANCHOR_URL", "")
ANCHOR_TOKEN = os.getenv("ANCHOR_TOKEN", "")
# S3 anchor settings. Credentials are never stored here: they come from the AWS
# environment or an instance role, and the bucket lives in a separate account.
ANCHOR_S3_BUCKET = os.getenv("ANCHOR_S3_BUCKET", "")
ANCHOR_S3_PREFIX = os.getenv("ANCHOR_S3_PREFIX", "youssef-ai/anchor/")
ANCHOR_S3_ENDPOINT = os.getenv("ANCHOR_S3_ENDPOINT", "")
# Object Lock retention. Start with GOVERNANCE; COMPLIANCE cannot be undone.
ANCHOR_S3_LOCK_MODE = os.getenv("ANCHOR_S3_LOCK_MODE", "GOVERNANCE")
ANCHOR_S3_RETENTION_DAYS = _int_env("ANCHOR_S3_RETENTION_DAYS", 30)
AUDIT_ANCHOR_EVERY = _int_env("AUDIT_ANCHOR_EVERY", 25)
MAX_CONCURRENT_TOOL_RUNS = max(1, _int_env("MAX_CONCURRENT_TOOL_RUNS", 2))
# A pending approval older than this is treated as expired.
APPROVAL_TTL_HOURS = max(1, _int_env("APPROVAL_TTL_HOURS", 24))

# --- Constrained decoding ----------------------------------------------------
# A plan is JSON, and a small model gets JSON wrong often enough that the cost is
# a second generation. Instead of parsing and retrying, the request carries a
# constraint built from the tool registry, so the invalid token is never sampled.
# How that is done depends on what the engine actually honours:
#   auto   - probe the engine once and use the strongest mechanism it accepts
#   grammar - send a GBNF grammar and trust the engine (llama.cpp's own field)
#   schema  - send a JSON schema in `format` (what Ollama documents)
#   json    - send neither, keep JSON mode, and say so in the status
CONSTRAINED_DECODING = os.getenv("CONSTRAINED_DECODING", "auto").strip().lower()
# A capability probe is one short generation, so its answer is kept: support for
# a request field changes when the engine is upgraded, not between two requests.
CONSTRAINT_PROBE_TTL_SECONDS = max(0, _int_env("CONSTRAINT_PROBE_TTL_SECONDS", 3600))
# A probe must answer quickly; it is a capability check, not a plan.
CONSTRAINT_PROBE_TIMEOUT_SECONDS = max(1, _int_env("CONSTRAINT_PROBE_TIMEOUT_SECONDS", 30))


# --- Streaming and background execution -------------------------------------
# A pause between streamed tokens, in milliseconds. It is 0 in normal use; it
# exists so a stream can be watched, and interrupted, in a live demo or a test.
STREAM_TOKEN_DELAY_MS = max(0, _int_env("STREAM_TOKEN_DELAY_MS", 0))
# The worker that runs queued tasks in the background, outside any request.
WORKER_ENABLED = os.getenv("WORKER_ENABLED", "1").strip() not in {"0", "false", "no"}
# How long the worker waits before it looks for queued work again.
WORKER_POLL_SECONDS = max(0.05, _int_env("WORKER_POLL_MS", 250) / 1000.0)


# --- Memory retrieval: how much of the question a memory must answer ---------
# A memory that shares no topic with the question is not neutral: the model reads
# it as context and answers the wrong thing. The gate is the fraction of the
# question's content words (stopwords already stripped) that a memory has to
# contain. 0.5 keeps a memory that shares half of the question and refuses one
# that shares a single common word out of many.
MEMORY_MIN_COVERAGE = min(1.0, max(0.0, _float_env("MEMORY_MIN_COVERAGE", 0.5)))
# How many memories may reach the prompt at once, and how many characters they
# may take together. The user-context section cap in prompt_assembly is the
# backstop; these are the numbers that decide it first.
MEMORY_RETRIEVAL_LIMIT = max(1, min(_int_env("MEMORY_RETRIEVAL_LIMIT", 3), 10))
MEMORY_MAX_CHARS = max(0, _int_env("MEMORY_MAX_CHARS", 600))


# --- Model routing -----------------------------------------------------------
# Which providers exist, and which of them the user actually configured. A
# provider that was never configured is never called, never probed and never
# used as a fallback: data does not leave the machine for a service nobody set
# up, and a fake reply never stands in for a real model.
# Ollama is the local second default (after Cloudflare), so it is on unless
# the operator explicitly turns it off with OLLAMA_ENABLED=0 — which is what
# a cloud deployment with no local model must set (docs/railway-deploy.md).
_ollama_flag = os.getenv("OLLAMA_ENABLED", "").strip().lower()
OLLAMA_ENABLED = _ollama_flag not in {"0", "false", "no", "off"}
# The order tried after the chosen provider. Empty means: the other configured
# provider, in the order ollama then openai_compatible. "mock" is never added
# automatically: a test reply must not stand in for a real answer.
AI_FALLBACK_CHAIN = os.getenv("AI_FALLBACK_CHAIN", "")
# A provider's health is remembered this long, so /api/runtime/status cannot
# turn into a load generator against a slow or dead engine.
PROVIDER_HEALTH_TTL_SECONDS = max(0, _int_env("PROVIDER_HEALTH_TTL_SECONDS", 5))
# A health probe must answer quickly: it is a liveness check, not a request.
PROVIDER_PROBE_TIMEOUT_MS = max(100, _int_env("PROVIDER_PROBE_TIMEOUT_MS", 2000))
# Opening a connection is short; waiting for the model to write is long.
PROVIDER_CONNECT_TIMEOUT_MS = max(100, _int_env("PROVIDER_CONNECT_TIMEOUT_MS", 5000))
PROVIDER_READ_TIMEOUT_SECONDS = max(1, _int_env("PROVIDER_READ_TIMEOUT_SECONDS", 120))
# One transient failure may be retried; a malformed request never is.
PROVIDER_MAX_ATTEMPTS = max(1, min(_int_env("PROVIDER_MAX_ATTEMPTS", 2), 5))
PROVIDER_RETRY_BACKOFF_MS = max(0, _int_env("PROVIDER_RETRY_BACKOFF_MS", 200))

# --- Public multi-user server mode -------------------------------------------
# AUTH_MODE=public: anyone may register; every person's data is isolated by
# user_id and the workspace is per-user. Registration can be closed by the
# operator, and each user has a daily task ceiling so one account cannot
# spend the whole free server.
ALLOW_REGISTRATION = os.getenv("ALLOW_REGISTRATION", "1").strip() not in {"0", "false", "no"}
USER_DAILY_TASK_LIMIT = max(1, _int_env("USER_DAILY_TASK_LIMIT", 100))
# Voice providers (optional; absent means voice is honestly unavailable).
VOICE_PROVIDER = os.getenv("VOICE_PROVIDER", "").strip().lower()
VOICE_BASE_URL = os.getenv("VOICE_BASE_URL", "").rstrip("/")
VOICE_API_KEY = os.getenv("VOICE_API_KEY", "")
STT_MODEL = os.getenv("STT_MODEL", "whisper-1")
TTS_MODEL = os.getenv("TTS_MODEL", "tts-1")
TTS_VOICE = os.getenv("TTS_VOICE", "alloy")
