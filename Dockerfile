# YOUSSEF AI server image: the Agent brain for the public multi-user mode.
# Light on purpose so a free tier can run it: Python + ffmpeg (local video
# assembly), no Android emulator, no bundled model. The model is a
# configured provider (cloud API or an external Ollama), never baked in.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg fonts-noto-core nodejs xvfb chromium xdotool \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/youssef-ai
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY templates ./templates
COPY run.py .

RUN useradd --create-home youssef \
    && mkdir -p /data/workspace \
    && chown -R youssef:youssef /srv/youssef-ai /data
USER youssef

# Public multi-user mode: account sessions gate every API route.
# Persistent data must live on a volume: free tiers with an ephemeral
# filesystem lose the database and workspaces on restart.
ENV AUTH_MODE=public \
    HOST=0.0.0.0 \
    DATABASE_PATH=/data/youssef_ai.db \
    WORKSPACE_DIR=/data/workspace \
    AUDIT_ANCHOR_PATH=/data/audit_anchor.jsonl \
    PROVIDER_SETTINGS_PATH=/data/provider_settings.json \
    PROVIDER_KEYS_PATH=/data/provider_keys.json \
    ALLOW_REGISTRATION=1 \
    USER_DAILY_TASK_LIMIT=20 \
    MAX_CONCURRENT_TOOL_RUNS=1 \
    WORKER_POLL_MS=1000 \
    EPHEMERAL_FS=0 \
    SUPABASE_SNAPSHOT_ENABLED=1 \
    SUPABASE_SNAPSHOT_INTERVAL_SECONDS=60 \
    AI_PROVIDER=auto \
    OLLAMA_ENABLED=0 \
    VIRTUAL_TERMINAL_ENABLED=1 \
    VIRTUAL_X11_ENABLED=1 \
    VIRTUAL_BROWSER_ENABLED=1 \
    YOUSSEF_RUNTIME=server
# Chromium+xdotool give the owner a real GUI browser in Xvfb.
# VIRTUAL_TERMINAL/X11/BROWSER are still owner-or-local gated: a regular
# public account gets the software framebuffer/browser state, never a
# shell. VIRTUAL_ANDROID_ENABLED stays unset: no KVM/SDK on free tiers,
# the probe reports that honestly instead of faking an Android phone.

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
    CMD python -c "import urllib.request,os; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('PORT','8000')+'/api/health', timeout=4)"

CMD ["sh", "-c", "python run.py --host 0.0.0.0 --port ${PORT:-8000}"]
