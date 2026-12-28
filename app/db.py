import sqlite3
from pathlib import Path
from .config import DATABASE_PATH

AGENT_SCHEMA = '''
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    goal TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'planning',
    plan TEXT NOT NULL DEFAULT '[]',
    result TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS task_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    step_index INTEGER NOT NULL,
    action TEXT NOT NULL,
    tool TEXT,
    args TEXT NOT NULL DEFAULT '{}',
    description TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    output TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(task_id) REFERENCES tasks(id)
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    actor TEXT,
    action TEXT NOT NULL,
    tool TEXT,
    task_id INTEGER,
    step_id INTEGER,
    approval_id INTEGER,
    args_hash TEXT,
    decision TEXT,
    outcome TEXT,
    detail TEXT,
    prev_hash TEXT,
    row_hash TEXT
);
CREATE TABLE IF NOT EXISTS audit_freeze (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    holder TEXT NOT NULL,
    fence INTEGER NOT NULL,
    pid INTEGER,
    host TEXT,
    started_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_recovery (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reason TEXT NOT NULL,
    fence INTEGER,
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    cleared_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_key_tombstones (
    key_id TEXT PRIMARY KEY,
    reason TEXT,
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_leases (
    task_id INTEGER PRIMARY KEY,
    owner TEXT NOT NULL,
    fencing_token INTEGER NOT NULL DEFAULT 1,
    expires_at TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS audit_redactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    audit_id INTEGER NOT NULL,
    old_row_hash TEXT,
    old_detail_hash TEXT,
    new_detail_hash TEXT,
    reason TEXT,
    at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS executions (
    approval_id INTEGER PRIMARY KEY,
    tool TEXT NOT NULL,
    args_hash TEXT,
    status TEXT NOT NULL DEFAULT 'started',
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    step_id INTEGER,
    tool TEXT NOT NULL,
    args TEXT NOT NULL DEFAULT '{}',
    reason TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    decided_by TEXT,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    decided_at TEXT
);
-- A standalone tool approval is one tool call with no task behind it. Once a
-- person approves it, the call is written here and run by the worker, so the
-- request that approved it never carries the tool. One row per approval: the
-- unique index is what makes a second approval of the same approval unable to
-- queue a second run.
CREATE TABLE IF NOT EXISTS tool_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    approval_id INTEGER NOT NULL UNIQUE,
    tool TEXT NOT NULL,
    args TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT 'api',
    status TEXT NOT NULL DEFAULT 'queued',
    ok INTEGER,
    result TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS tool_jobs_queue ON tool_jobs(status, id);
-- The last health probe of each provider, kept in the database rather than in
-- one process: two workers serving the same database then report the same
-- truth, and a restart does not turn a dead engine into a fresh probe storm.
-- checked_at is a Unix timestamp in seconds, so the expiry is comparable across
-- processes without trusting anyone's monotonic clock.
CREATE TABLE IF NOT EXISTS provider_health (
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    checked_at REAL NOT NULL
);
-- Streaming chat. Every event is stored here before it is sent, and its seq is
-- the id a client resumes from, so the stream can be replayed exactly.
CREATE TABLE IF NOT EXISTS stream_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    reply_id TEXT NOT NULL,
    type TEXT NOT NULL,
    data TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(conversation_id, seq)
);
CREATE INDEX IF NOT EXISTS stream_events_conversation ON stream_events(conversation_id, seq);
-- Project management: a named body of work; agent tasks link to it through
-- tasks.project_id, milestones track its checkpoints.
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    salt TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS user_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS milestones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    due TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY(project_id) REFERENCES projects(id)
);
-- One row per reply that was streamed, so a reply cut off by a disconnect or a
-- crash is marked partial instead of looking finished.
CREATE TABLE IF NOT EXISTS stream_replies (
    reply_id TEXT PRIMARY KEY,
    conversation_id INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'streaming',
    content TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    last_seq INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
'''


def connect():
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    # Concurrent API/worker writers wait briefly instead of failing with
    # "database is locked" on the first collision.
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _ensure_column(conn, table: str, column: str, ddl: str) -> None:
    """Add a column only when it is missing, so existing databases keep working."""
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


def ensure_database_id() -> str:
    """A stable identity for this database.

    A file path changes when the database is moved or copied, so it cannot name
    an anchor's owner. A value written once inside the database does.
    """
    import uuid

    with connect() as c:
        row = c.execute("SELECT value FROM meta WHERE key='database_id'").fetchone()
        if row:
            return row["value"]
        value = uuid.uuid4().hex
        c.execute("INSERT INTO meta(key, value) VALUES ('database_id', ?)", (value,))
        return value


def database_id() -> str:
    with connect() as c:
        row = c.execute("SELECT value FROM meta WHERE key='database_id'").fetchone()
    return row["value"] if row else ""


def _backfill_approval_hashes() -> int:
    """Give approvals written before the fingerprint existed their real hash.

    Without this an old approval looks approved but can never be consumed,
    because its stored fingerprint is empty and the claim compares it with a
    freshly computed one. The hash is computed from the approval's own stored
    tool and arguments, so an old approval still authorises exactly what it was
    granted for — and nothing else.
    """
    import json

    from .agent.approvals import args_hash  # local import: approvals reads this module

    fixed = 0
    with connect() as c:
        rows = c.execute("SELECT id, tool, args FROM approvals WHERE args_hash IS NULL OR args_hash=''").fetchall()
        for row in rows:
            try:
                stored = json.loads(row["args"] or "{}")
            except (TypeError, ValueError):
                continue  # unreadable arguments stay refused
            c.execute("UPDATE approvals SET args_hash=? WHERE id=?", (args_hash(row["tool"], stored), row["id"]))
            fixed += 1
    return fixed


def init_db():
    with connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT 'محادثة جديدة',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id INTEGER NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            provider TEXT,
            model TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(conversation_id) REFERENCES conversations(id)
        );
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS auth_sessions (
            id TEXT PRIMARY KEY,
            secret_hash TEXT NOT NULL,
            device TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            last_seen INTEGER,
            expires_at INTEGER NOT NULL,
            revoked_at INTEGER,
            revoked_reason TEXT
        );
        CREATE INDEX IF NOT EXISTS auth_sessions_open ON auth_sessions(revoked_at, expires_at);
        CREATE TABLE IF NOT EXISTS auth_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            identity TEXT NOT NULL,
            at INTEGER NOT NULL,
            outcome TEXT NOT NULL DEFAULT 'failure'
        );
        CREATE INDEX IF NOT EXISTS auth_attempts_identity ON auth_attempts(identity, at);
        ''')
        # Phase 2 tables. Additive only: the Phase 1 tables above are untouched.
        c.executescript(AGENT_SCHEMA)
        # Which provider produced a reply is part of the record, not only part of
        # the live answer: a reloaded conversation must still say who answered.
        # A database written before these columns existed keeps every row, with
        # an empty provider, which reads as "not recorded".
        _ensure_column(c, "messages", "provider", "provider TEXT")
        _ensure_column(c, "messages", "model", "model TEXT")
        _ensure_column(c, "memories", "kind", "kind TEXT NOT NULL DEFAULT 'note'")
        _ensure_column(c, "memories", "tags", "tags TEXT NOT NULL DEFAULT ''")
        # Phase 3 (MVP): the folded form of a memory, for duplicate detection,
        # and the time it was last edited. Old rows keep working: an empty key is
        # filled by memory.migrate() below.
        _ensure_column(c, "memories", "content_key", "content_key TEXT NOT NULL DEFAULT ''")
        # The folded copy that the search index holds; the original stays in
        # `content` and is what every caller reads back.
        _ensure_column(c, "memories", "search_text", "search_text TEXT NOT NULL DEFAULT ''")
        _ensure_column(c, "memories", "updated_at", "updated_at TEXT")
        # Phase 3 (MVP): a retry is a fresh attempt that points at the task it
        # replaces, so a consumed approval can never be spent twice.
        _ensure_column(c, "tasks", "retry_of", "retry_of INTEGER")
        _ensure_column(c, "tasks", "attempt", "attempt INTEGER NOT NULL DEFAULT 1")
        _ensure_column(c, "tasks", "canceled_at", "canceled_at TEXT")
        # The queue keeps the step limit the request asked for, so a task that is
        # planned later, by the worker, is planned under the same ceiling.
        _ensure_column(c, "tasks", "max_steps", "max_steps INTEGER")
        # Multi-agent: a child task points at its parent, and the parent is
        # marked kind='multi' so the worker advances it through the
        # coordinator instead of the single-task planner.
        _ensure_column(c, "tasks", "parent_id", "parent_id INTEGER")
        _ensure_column(c, "tasks", "project_id", "project_id INTEGER")
        # Multi-user isolation: NULL is the local single owner; a public
        # server stamps every row with its user and filters by it.
        _ensure_column(c, "conversations", "summary", "summary TEXT NOT NULL DEFAULT ''")
        _ensure_column(c, "conversations", "summary_up_to", "summary_up_to INTEGER NOT NULL DEFAULT 0")
        for _table in ("tasks", "memories", "projects", "conversations", "approvals", "tool_jobs"):
            _ensure_column(c, _table, "user_id", "user_id INTEGER")
        _ensure_column(c, "tasks", "kind", "kind TEXT NOT NULL DEFAULT 'single'")
        # Guest onboarding from the Android app: display name + age only.
        _ensure_column(c, "users", "display_name", "display_name TEXT NOT NULL DEFAULT ''")
        _ensure_column(c, "users", "age", "age INTEGER")
        # Verified email of a Supabase shadow account only (username
        # sb:<uuid>); local registrations never write this column, so
        # it can be trusted as IdP-verified identity for owner checks.
        _ensure_column(c, "users", "email", "email TEXT NOT NULL DEFAULT ''")
        # Owner Admin Dashboard: stored role is only user|admin. The OWNER
        # is never a stored role: it comes from server config (identity.py)
        # so no database edit or API call can mint/demote the owner.
        _ensure_column(c, "users", "role", "role TEXT NOT NULL DEFAULT 'user'")
        _ensure_column(c, "users", "status", "status TEXT NOT NULL DEFAULT 'active'")
        _ensure_column(c, "users", "last_login_at", "last_login_at TEXT")
        _ensure_column(c, "users", "last_seen_at", "last_seen_at TEXT")
        c.execute("CREATE INDEX IF NOT EXISTS users_last_seen ON users(last_seen_at)")
        c.execute("CREATE INDEX IF NOT EXISTS users_role_status ON users(role, status)")
        # Per-user usage ledger for the Owner Admin Dashboard: request
        # kind + path only, never message content or secrets.
        c.execute("""CREATE TABLE IF NOT EXISTS usage_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            kind TEXT NOT NULL,
            path TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""")
        c.execute("CREATE INDEX IF NOT EXISTS usage_user_time ON usage_events(user_id, created_at)")
        c.execute("CREATE INDEX IF NOT EXISTS usage_kind_time ON usage_events(kind, created_at)")
        # Owner/agent list paths: per-user conversations, messages, tasks,
        # approvals, jobs and sessions must not scan whole tables as the
        # public server grows.
        for _ddl in (
            "CREATE INDEX IF NOT EXISTS conversations_user ON conversations(user_id, id)",
            "CREATE INDEX IF NOT EXISTS messages_conversation ON messages(conversation_id, id)",
            "CREATE INDEX IF NOT EXISTS tasks_user_created ON tasks(user_id, created_at)",
            "CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(status, id)",
            "CREATE INDEX IF NOT EXISTS approvals_user_status ON approvals(user_id, status, id)",
            "CREATE INDEX IF NOT EXISTS tool_jobs_user ON tool_jobs(user_id, id)",
            "CREATE INDEX IF NOT EXISTS user_sessions_user ON user_sessions(user_id, expires_at)",
            "CREATE INDEX IF NOT EXISTS audit_log_action ON audit_log(action, id)",
        ):
            c.execute(_ddl)
        # Phase 2.5: approvals are bound to exact arguments and are single use.
        _ensure_column(c, "approvals", "args_hash", "args_hash TEXT NOT NULL DEFAULT ''")
        _ensure_column(c, "approvals", "consumed_at", "consumed_at TEXT")
        # Phase 2.5: the audit log is a hash chain, so edits are detectable.
        _ensure_column(c, "audit_log", "prev_hash", "prev_hash TEXT")
        _ensure_column(c, "audit_log", "row_hash", "row_hash TEXT")
    # Rows written before the chain existed get their place in it, once. A row
    # that already has a hash is never rewritten.
    from .services import audit  # local import: audit reads this module

    audit.backfill()
    _backfill_approval_hashes()
    ensure_database_id()
    # The memory index is a migration of its own: it creates the FTS5 table and
    # its triggers only when they are missing, and backfills rows written before
    # they existed. Running it twice adds nothing.
    from .memory import migrate as migrate_memory

    migrate_memory()
    # Lessons: the agent's own record of its mistakes. Its index is created the
    # same way, and running this twice adds nothing.
    from .lessons import migrate as migrate_lessons

    migrate_lessons()
    from .agent import recovery  # local import: recovery reads these tables

    recovery.reconcile()
