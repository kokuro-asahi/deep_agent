import json
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.config import Settings, get_settings
from app.passwords import hash_password
from app.retry import retry_sync
from app.usage import empty_usage


class BusinessStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.pool: ConnectionPool | None = None

    def start(self) -> None:
        if self.pool is not None:
            return
        retry_sync(self._start_pool, attempts=3, initial_delay=0.5)

    def _start_pool(self) -> None:
        self.pool = ConnectionPool(
            conninfo=self.database_uri(), kwargs={"row_factory": dict_row},
            min_size=self.settings.pg_pool_min, max_size=self.settings.pg_pool_max, open=True,
        )
        try:
            self.setup()
        except Exception:
            self.stop()
            raise

    def stop(self) -> None:
        if self.pool is not None:
            self.pool.close()
        self.pool = None

    def database_uri(self) -> str:
        from urllib.parse import quote_plus

        user = quote_plus(self.settings.pg_user)
        password = quote_plus(self.settings.pg_password)
        return (
            f"postgresql://{user}:{password}"
            f"@{self.settings.pg_host}:{self.settings.pg_port}/{self.settings.pg_database}"
        )

    def setup(self) -> None:
        with self.connection() as conn:
            from app.subagent_store import setup_subagents

            # Uvicorn workers may start concurrently against an empty schema.
            conn.execute("SELECT pg_advisory_xact_lock(731421, 1)")
            setup_subagents(conn)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS app_users (
                    user_id TEXT PRIMARY KEY CHECK (length(btrim(user_id)) > 0),
                    username TEXT NOT NULL UNIQUE CHECK (length(btrim(username)) > 0),
                    password TEXT NOT NULL CHECK (length(password) > 0),
                    access_level SMALLINT NOT NULL DEFAULT 1 CHECK (access_level BETWEEN 1 AND 3),
                    is_admin BOOLEAN NOT NULL DEFAULT false,
                    is_active BOOLEAN NOT NULL DEFAULT true,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    last_login_at TIMESTAMPTZ
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL REFERENCES app_users(user_id) ON DELETE CASCADE,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    expires_at TIMESTAMPTZ NOT NULL
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions (user_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry ON auth_sessions (expires_at)")
            self._ensure_default_admin(conn)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_threads (
                    id BIGSERIAL PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    checkpoint_thread_id TEXT NOT NULL,
                    agent_role TEXT,
                    agent_prompt TEXT,
                    active_skill_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
                    context_version INTEGER NOT NULL DEFAULT 1,
                    last_sequence INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE (user_id, thread_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_runs (
                    run_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT,
                    usage JSONB,
                    error JSONB,
                    metadata JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    completed_at TIMESTAMPTZ
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_messages (
                    id BIGSERIAL PRIMARY KEY,
                    message_id TEXT NOT NULL UNIQUE,
                    run_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    thread_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    message_order INTEGER NOT NULL DEFAULT 0,
                    role TEXT NOT NULL,
                    content JSONB NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    UNIQUE (user_id, thread_id, sequence, message_order)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS api_request_logs (
                    id BIGSERIAL PRIMARY KEY,
                    request_id TEXT NOT NULL UNIQUE,
                    run_id TEXT,
                    user_id TEXT,
                    thread_id TEXT,
                    method TEXT NOT NULL,
                    path TEXT NOT NULL,
                    route TEXT,
                    query_string TEXT,
                    status TEXT NOT NULL,
                    status_code INTEGER,
                    duration_ms INTEGER,
                    response_size_bytes INTEGER,
                    client_host TEXT,
                    user_agent TEXT,
                    error JSONB,
                    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    completed_at TIMESTAMPTZ
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS agent_event_logs (
                    id BIGSERIAL PRIMARY KEY,
                    request_id TEXT,
                    run_id TEXT,
                    user_id TEXT,
                    thread_id TEXT,
                    event_type TEXT NOT NULL,
                    event_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    duration_ms INTEGER,
                    attempt INTEGER,
                    input_summary JSONB,
                    output_summary JSONB,
                    error JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            conn.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS budget_tools BIGINT NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS budget_tokens BIGINT NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE api_request_logs ADD COLUMN IF NOT EXISTS run_id TEXT")
            conn.execute("ALTER TABLE api_request_logs ADD COLUMN IF NOT EXISTS user_id TEXT")
            conn.execute("ALTER TABLE api_request_logs ADD COLUMN IF NOT EXISTS thread_id TEXT")
            conn.execute("ALTER TABLE agent_threads ADD COLUMN IF NOT EXISTS agent_prompt TEXT")
            conn.execute("ALTER TABLE agent_threads ADD COLUMN IF NOT EXISTS active_skill_ids JSONB NOT NULL DEFAULT '[]'::jsonb")
            conn.execute("ALTER TABLE agent_messages ADD COLUMN IF NOT EXISTS message_order INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                UPDATE agent_messages
                SET message_order = CASE role
                    WHEN 'user' THEN 0
                    WHEN 'tool_call' THEN 100
                    WHEN 'tool_callback' THEN 200
                    WHEN 'assistant' THEN 1000
                    ELSE 900
                END
                WHERE message_order = 0 AND role <> 'user'
                """
            )
            conn.execute("ALTER TABLE agent_messages DROP CONSTRAINT IF EXISTS agent_messages_user_id_thread_id_sequence_role_key")
            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_messages_sequence_order
                ON agent_messages (user_id, thread_id, sequence, message_order)
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_threads_user ON agent_threads (user_id, updated_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_runs_thread ON agent_runs (user_id, thread_id, created_at DESC)")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_messages_thread ON agent_messages "
                "(user_id, thread_id, sequence DESC)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_api_request_logs_started ON api_request_logs (started_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_api_request_logs_path ON api_request_logs (path, started_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_api_request_logs_status ON api_request_logs (status, started_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_api_request_logs_run ON api_request_logs (run_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_event_logs_request ON agent_event_logs (request_id, created_at ASC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_event_logs_run ON agent_event_logs (run_id, created_at ASC)")
            conn.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_agent_event_logs_browser_timing
                ON agent_event_logs (run_id, event_name) WHERE event_type = 'browser_timing'
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_event_logs_thread ON agent_event_logs (user_id, thread_id, created_at ASC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_event_logs_status ON agent_event_logs (status, created_at DESC)")
            from app.sandbox.store import setup_sandbox_tables
            from app.run_events import setup_run_events
            from app.video_store import setup_video_jobs

            setup_sandbox_tables(conn)
            setup_run_events(conn)
            setup_video_jobs(conn)
            conn.commit()

    def _ensure_default_admin(self, conn) -> None:
        # A fixed ID makes this one-time seed safe even after renaming the login account.
        if conn.execute("SELECT 1 FROM app_users WHERE user_id = 'admin'").fetchone():
            return
        conn.execute("""
            INSERT INTO app_users (user_id, username, password, access_level, is_admin, is_active)
            VALUES ('admin', %s, %s, 3, true, true)
            ON CONFLICT DO NOTHING
        """, (self.settings.auth_admin_username, hash_password(self.settings.auth_admin_password)))

    def ensure_default_admin(self) -> None:
        with self.connection() as conn:
            self._ensure_default_admin(conn)
            conn.commit()

    def list_accounts(self, search: str, limit: int, offset: int) -> dict[str, Any]:
        with self.connection() as conn:
            pattern = f"%{search}%"
            total = conn.execute("SELECT count(*) AS n FROM app_users WHERE username ILIKE %s", (pattern,)).fetchone()["n"]
            rows = conn.execute("""
                SELECT user_id, username, access_level, is_admin, is_active, created_at, updated_at, last_login_at
                FROM app_users WHERE username ILIKE %s
                ORDER BY created_at DESC, user_id LIMIT %s OFFSET %s
            """, (pattern, limit, offset)).fetchall()
            return {"users": rows, "total": total}

    def create_account(self, values: dict[str, Any]) -> dict[str, Any]:
        with self.connection() as conn:
            row = conn.execute("""
                INSERT INTO app_users (user_id, username, password, access_level, is_admin, is_active)
                VALUES (%s, %s, %s, %s, %s, %s)
                RETURNING user_id, username, access_level, is_admin, is_active, created_at, updated_at, last_login_at
            """, (f"user_{uuid4().hex}", values["username"], hash_password(values["password"]),
                  values["access_level"], values["is_admin"], values["is_active"])).fetchone()
            conn.commit()
            return row

    def update_account(self, user_id: str, actor_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        from app.auth import auth_error

        allowed = {"username", "password", "access_level", "is_admin", "is_active"}
        if not values or set(values) - allowed:
            raise ValueError("Unsupported account changes")
        values = dict(values)
        if "password" in values:
            values["password"] = hash_password(values["password"])
        with self.connection() as conn:
            # Lock and recheck the actor to prevent writes after another admin revokes their role.
            # Consistent lock ordering also avoids deadlocks between two editing administrators.
            rows = conn.execute(
                "SELECT user_id, is_admin, is_active FROM app_users "
                "WHERE user_id IN (%s, %s) ORDER BY user_id FOR UPDATE", (actor_id, user_id),
            ).fetchall()
            by_id = {row["user_id"]: row for row in rows}
            actor = by_id.get(actor_id)
            if not actor or not actor["is_admin"] or not actor["is_active"]:
                raise auth_error(403, "ACCESS_DENIED", "需要管理员权限")
            if user_id not in by_id:
                return None
            if user_id == actor_id and (values.get("is_admin") is False or values.get("is_active") is False):
                raise auth_error(403, "SELF_ACCOUNT_PROTECTED", "不能停用当前账号或取消自己的管理员权限")
            assignments = sql.SQL(", ").join(
                sql.SQL("{} = %s").format(sql.Identifier(field)) for field in values
            )
            row = conn.execute(sql.SQL("""
                UPDATE app_users SET {}, updated_at = now() WHERE user_id = %s
                RETURNING user_id, username, access_level, is_admin, is_active, created_at, updated_at, last_login_at
            """).format(assignments), (*values.values(), user_id)).fetchone()
            if "password" in values or values.get("is_active") is False:
                conn.execute("DELETE FROM auth_sessions WHERE user_id = %s", (user_id,))
            conn.commit()
            return row

    def get_login_user(self, username: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            return conn.execute(
                "SELECT * FROM app_users WHERE username = %s", (username,)
            ).fetchone()

    def create_auth_session(self, user_id: str, password_hash: str, token_hash: str, expires_at: datetime) -> bool:
        with self.connection() as conn:
            # Recheck credentials under a row lock so disabling an account during login is respected.
            user = conn.execute(
                "SELECT user_id FROM app_users WHERE user_id = %s AND password = %s "
                "AND is_active = true FOR UPDATE", (user_id, password_hash),
            ).fetchone()
            if user is None:
                return False
            conn.execute("DELETE FROM auth_sessions WHERE expires_at <= now()")
            conn.execute(
                "INSERT INTO auth_sessions (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
                (token_hash, user_id, expires_at),
            )
            conn.execute(
                "UPDATE app_users SET last_login_at = now() WHERE user_id = %s", (user_id,)
            )
            conn.commit()
            return True

    def get_session_user(self, token_hash: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            return conn.execute("""
                SELECT u.user_id, u.username, u.access_level, u.is_admin
                FROM auth_sessions s JOIN app_users u ON u.user_id = s.user_id
                WHERE s.token_hash = %s AND s.expires_at > now() AND u.is_active = true
            """, (token_hash,)).fetchone()

    def delete_auth_session(self, token_hash: str) -> None:
        with self.connection() as conn:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash = %s", (token_hash,))
            conn.commit()

    def start_api_request_log(
        self,
        request_id: str,
        method: str,
        path: str,
        route: str | None,
        query_string: str,
        client_host: str | None,
        user_agent: str | None,
    ) -> int:
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO api_request_logs (
                    request_id, method, path, route, query_string, status, client_host, user_agent
                )
                VALUES (%s, %s, %s, %s, %s, 'running', %s, %s)
                RETURNING id
                """,
                (request_id, method, path, route, query_string, client_host, user_agent),
            ).fetchone()
            conn.commit()
            return int(row["id"])

    def complete_api_request_log(
        self,
        log_id: int,
        status_code: int,
        duration_ms: int,
        response_size_bytes: int,
        status: str,
        error: dict[str, Any] | None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE api_request_logs
                SET
                    status = %s,
                    status_code = %s,
                    duration_ms = %s,
                    response_size_bytes = %s,
                    error = %s,
                    completed_at = %s
                WHERE id = %s
                """,
                (
                    status,
                    status_code,
                    duration_ms,
                    response_size_bytes,
                    Jsonb(error) if error else None,
                    datetime.now(timezone.utc),
                    log_id,
                ),
            )
            conn.commit()

    def attach_api_request_context(
        self,
        request_id: str,
        run_id: str | None,
        user_id: str | None,
        thread_id: str | None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE api_request_logs
                SET
                    run_id = COALESCE(%s, run_id),
                    user_id = COALESCE(%s, user_id),
                    thread_id = COALESCE(%s, thread_id)
                WHERE request_id = %s
                """,
                (run_id, user_id, thread_id, request_id),
            )
            conn.commit()

    def record_agent_event(
        self,
        request_id: str | None,
        run_id: str | None,
        user_id: str | None,
        thread_id: str | None,
        event_type: str,
        event_name: str,
        status: str,
        duration_ms: int | None = None,
        attempt: int | None = None,
        input_summary: dict[str, Any] | None = None,
        output_summary: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO agent_event_logs (
                    request_id, run_id, user_id, thread_id,
                    event_type, event_name, status, duration_ms, attempt,
                    input_summary, output_summary, error
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    request_id,
                    run_id,
                    user_id,
                    thread_id,
                    event_type,
                    event_name,
                    status,
                    duration_ms,
                    attempt,
                    Jsonb(input_summary) if input_summary else None,
                    Jsonb(output_summary) if output_summary else None,
                    Jsonb(error) if error else None,
                ),
            )
            conn.commit()

    def start_model_call(self, request_id, run_id, user_id, thread_id, started_at, details):
        with self.connection() as conn:
            row = conn.execute("""
                INSERT INTO agent_event_logs (
                    request_id, run_id, user_id, thread_id, event_type, event_name,
                    status, created_at, input_summary
                ) VALUES (%s, %s, %s, %s, 'model', 'model.call', 'running', %s, %s)
                RETURNING id
            """, (request_id, run_id, user_id, thread_id, started_at, Jsonb(details))).fetchone()
            return row["id"]

    def finish_model_call(self, event_id, status, duration_ms, details, output):
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_event_logs
                SET status = %s, duration_ms = %s, input_summary = %s, output_summary = %s
                WHERE id = %s AND event_name = 'model.call'
            """, (status, duration_ms, Jsonb(details), Jsonb(output), event_id))

    def record_run_timings(self, request_id, run_id, user_id, thread_id, rows):
        with self.connection() as conn:
            with conn.cursor() as cursor:
                cursor.executemany("""
                    INSERT INTO agent_event_logs (
                        request_id, run_id, user_id, thread_id, event_type, event_name,
                        status, duration_ms, input_summary, output_summary, created_at
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s::timestamptz, now()))
                """, [
                    (request_id, run_id, user_id, thread_id, event_type, event_name,
                     status, elapsed, Jsonb(details), Jsonb(output) if output else None,
                     details.get("started_at") if event_name == "model.call" and details.get("timing_source") == "http_request" else None)
                    for event_type, event_name, status, elapsed, details, output in rows
                ])
            conn.commit()

    def record_browser_timing(self, request_id, run_id, user_id, event_name, duration_ms):
        with self.connection() as conn:
            conn.execute("""
                INSERT INTO agent_event_logs (
                    request_id, run_id, user_id, thread_id, event_type, event_name, status, duration_ms
                )
                SELECT %s, run_id, user_id, thread_id, 'browser_timing', %s,
                    CASE WHEN %s = 'browser.terminal_received' THEN status ELSE 'completed' END, %s
                FROM agent_runs WHERE run_id = %s AND user_id = %s
                    AND (%s <> 'browser.terminal_received' OR status IN ('completed', 'failed', 'cancelled'))
                ON CONFLICT (run_id, event_name) WHERE event_type = 'browser_timing' DO NOTHING
            """, (request_id, event_name, event_name, duration_ms, run_id, user_id, event_name))
            conn.commit()

    def get_thread(self, user_id: str, thread_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            return conn.execute(
                """
                SELECT user_id, thread_id, checkpoint_thread_id, agent_role, agent_prompt, active_skill_ids, context_version, last_sequence
                FROM agent_threads
                WHERE user_id = %s AND thread_id = %s
                """,
                (user_id, thread_id),
            ).fetchone()

    def latest_run_status(self, user_id: str, thread_id: str) -> str | None:
        with self.connection() as conn:
            row = conn.execute(
                """
                SELECT status FROM agent_runs
                WHERE user_id = %s AND thread_id = %s
                ORDER BY created_at DESC LIMIT 1
                """,
                (user_id, thread_id),
            ).fetchone()
        return row["status"] if row else None

    def delete_thread(self, user_id: str, thread_id: str) -> bool:
        """Delete owned conversation data atomically, serialized with Run admission."""
        from fastapi import HTTPException
        from app.errors import ErrorCode, error_info

        def busy():
            return HTTPException(409, detail={"error": error_info(
                ErrorCode.SESSION_BUSY, "会话或后台子任务仍在执行，请完成后再删除")})

        with self.connection() as conn:
            args = (user_id, thread_id)
            if not conn.execute("SELECT 1 FROM agent_threads WHERE user_id=%s AND thread_id=%s", args).fetchone():
                return False
            key = json.dumps([user_id, thread_id], ensure_ascii=True)
            acquired = conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 731420)) AS acquired", (key,)
            ).fetchone()["acquired"]
            if not acquired:
                raise busy()
            thread = conn.execute("""
                SELECT checkpoint_thread_id, context_version FROM agent_threads
                WHERE user_id=%s AND thread_id=%s FOR UPDATE
            """, args).fetchone()
            if not thread:
                return False
            if conn.execute("""
                SELECT 1 FROM agent_subtasks WHERE user_id=%s AND thread_id=%s
                AND status IN ('pending','running','cancelling') LIMIT 1
            """, args).fetchone():
                raise busy()

            # Echo installations may not have checkpoint tables. Match exact
            # versioned IDs, not LIKE prefixes containing user-controlled text.
            for table in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
                if conn.execute("SELECT to_regclass(%s) AS name", (table,)).fetchone()["name"] is not None:
                    conn.execute(sql.SQL("""
                        DELETE FROM {} WHERE thread_id=%s OR thread_id IN (
                            SELECT %s || version::text FROM generate_series(1,%s) AS version)
                    """).format(sql.Identifier(table)), (
                        thread["checkpoint_thread_id"], f"{user_id}:{thread_id}:v", thread["context_version"],
                    ))
            for table in ("agent_messages", "agent_subtasks", "agent_video_jobs",
                          "agent_session_sandboxes", "agent_session_runs", "agent_runs", "agent_threads"):
                conn.execute(sql.SQL("DELETE FROM {} WHERE user_id=%s AND thread_id=%s").format(
                    sql.Identifier(table)), args)
            # agent_run_events is removed by agent_runs' ON DELETE CASCADE.
            conn.commit()
        return True

    def list_users(self, limit: int = 100) -> list[str]:
        """Return user IDs that have created at least one thread, newest first."""
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT user_id, max(updated_at) AS last_active_at
                FROM agent_threads
                GROUP BY user_id
                ORDER BY last_active_at DESC
                LIMIT %s
                """,
                (limit,),
            ).fetchall()
        return [str(row["user_id"]) for row in rows]

    def list_threads(self, user_id: str, limit: int = 100) -> list[dict[str, Any]]:
        """List a user's conversations with a compact title derived from their first prompt."""
        with self.connection() as conn:
            return conn.execute(
                """
                SELECT
                    thread.thread_id,
                    thread.agent_role,
                    thread.active_skill_ids,
                    thread.updated_at,
                    COALESCE(prompt.title, thread.agent_role, '新的 Agent 对话') AS title
                FROM agent_threads AS thread
                LEFT JOIN LATERAL (
                    SELECT COALESCE(message.content->0->>'text', '') AS title
                    FROM agent_messages AS message
                    WHERE message.user_id = thread.user_id
                      AND message.thread_id = thread.thread_id
                      AND message.role = 'user'
                    ORDER BY message.sequence ASC, message.message_order ASC, message.id ASC
                    LIMIT 1
                ) AS prompt ON TRUE
                WHERE thread.user_id = %s
                ORDER BY thread.updated_at DESC
                LIMIT %s
                """,
                (user_id, limit),
            ).fetchall()

    def get_or_create_thread(
        self,
        user_id: str,
        thread_id: str | None,
        agent_role: str | None,
        agent_prompt: str | None,
        active_skill_ids: list[str],
    ) -> dict[str, Any] | None:
        if thread_id:
            return self.get_thread(user_id, thread_id)

        new_thread_id = f"thread_{uuid4().hex}"
        checkpoint_thread_id = self.checkpoint_thread_id(user_id, new_thread_id, 1)
        with self.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO agent_threads (
                    user_id, thread_id, checkpoint_thread_id, agent_role, agent_prompt, active_skill_ids, context_version
                )
                VALUES (%s, %s, %s, %s, %s, %s, 1)
                ON CONFLICT (user_id, thread_id) DO UPDATE
                SET updated_at = now()
                RETURNING user_id, thread_id, checkpoint_thread_id, agent_role, agent_prompt, active_skill_ids, context_version, last_sequence
                """,
                (user_id, new_thread_id, checkpoint_thread_id, agent_role, agent_prompt if agent_role is None else None, Jsonb(active_skill_ids)),
            ).fetchone()
            conn.commit()
            return row

    def create_run(
        self,
        run_id: str,
        user_id: str,
        thread_id: str,
        metadata: dict[str, Any],
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO agent_runs (
                    run_id, user_id, thread_id, status, usage, metadata
                )
                VALUES (%s, %s, %s, 'running', %s, %s)
                """,
                (
                    run_id,
                    user_id,
                    thread_id,
                    Jsonb({"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}),
                    Jsonb(metadata),
                ),
            )
            conn.commit()

    def complete_run(self, run_id: str, message: str, usage: dict[str, Any] | None = None) -> bool:
        with self.connection() as conn:
            row = conn.execute(
                """
                UPDATE agent_runs
                SET status = 'completed', message = %s, usage = %s, completed_at = %s
                WHERE run_id = %s AND status='running'
                RETURNING run_id
                """,
                (
                    message,
                    Jsonb(usage or {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}),
                    datetime.now(timezone.utc),
                    run_id,
                ),
            ).fetchone()
            conn.commit()
            return row is not None

    def save_run_progress(self, run_id, message, usage):
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_runs SET message=%s, usage=%s
                WHERE run_id=%s AND status IN ('running','cancelling')
            """, (message, Jsonb(usage), run_id))
            conn.commit()

    def fail_run(self, run_id: str, code: str, message: str, retryable: bool,
                 usage: dict[str, Any] | None = None) -> dict[str, Any] | None:
        error = {"code": code, "message": message, "retryable": retryable}
        with self.connection() as conn:
            row = conn.execute(
                """
                UPDATE agent_runs
                SET status = 'failed', error = %s, usage = COALESCE(%s, usage, %s), completed_at = %s
                WHERE run_id = %s AND status='running'
                RETURNING run_id
                """,
                (Jsonb(error), Jsonb(usage) if usage is not None else None, Jsonb(empty_usage()),
                 datetime.now(timezone.utc), run_id),
            ).fetchone()
            conn.commit()
        return error if row else None

    def next_sequence(self, user_id: str, thread_id: str) -> int:
        with self.connection() as conn:
            row = conn.execute(
                """
                UPDATE agent_threads
                SET last_sequence = last_sequence + 1, updated_at = now()
                WHERE user_id = %s AND thread_id = %s
                RETURNING last_sequence
                """,
                (user_id, thread_id),
            ).fetchone()
            conn.commit()
            return int(row["last_sequence"])

    def save_message(
        self,
        run_id: str,
        user_id: str,
        thread_id: str,
        sequence: int,
        role: str,
        content: list[dict[str, Any]],
        message_order: int = 0,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO agent_messages (
                    message_id, run_id, user_id, thread_id, sequence, message_order, role, content
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (user_id, thread_id, sequence, message_order) DO UPDATE
                SET
                    role = EXCLUDED.role,
                    content = EXCLUDED.content
                """,
                (
                    f"message_{uuid4().hex}",
                    run_id,
                    user_id,
                    thread_id,
                    sequence,
                    message_order,
                    role,
                    Jsonb(content),
                ),
            )
            conn.commit()

    def save_trace_messages(
        self,
        run_id: str,
        user_id: str,
        thread_id: str,
        sequence: int,
        messages: list[dict[str, Any]],
        start_order: int = 100,
    ) -> None:
        if not messages:
            return
        with self.connection() as conn:
            for index, message in enumerate(messages):
                conn.execute(
                    """
                    INSERT INTO agent_messages (
                        message_id, run_id, user_id, thread_id, sequence, message_order, role, content
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (user_id, thread_id, sequence, message_order) DO UPDATE
                    SET
                        role = EXCLUDED.role,
                        content = EXCLUDED.content
                    """,
                    (
                        f"message_{uuid4().hex}",
                        run_id,
                        user_id,
                        thread_id,
                        sequence,
                        start_order + index,
                        message["role"],
                        Jsonb(message["content"]),
                    ),
                )
            conn.commit()

    def paged_conversations(
        self, user_id: str, thread_id: str, page: int, page_size: int
    ) -> tuple[list[dict[str, Any]], int]:
        with self.connection() as conn:
            total = conn.execute(
                """
                SELECT count(DISTINCT sequence) AS total
                FROM agent_messages
                WHERE user_id = %s AND thread_id = %s AND role IN ('user', 'assistant')
                """,
                (user_id, thread_id),
            ).fetchone()["total"]
            sequences = conn.execute(
                """
                SELECT sequence
                FROM agent_messages
                WHERE user_id = %s AND thread_id = %s AND role IN ('user', 'assistant')
                GROUP BY sequence
                ORDER BY sequence DESC
                OFFSET %s LIMIT %s
                """,
                (user_id, thread_id, (page - 1) * page_size, page_size),
            ).fetchall()
            if not sequences:
                return [], int(total)
            sequence_values = [row["sequence"] for row in sequences]
            messages = conn.execute(
                """
                SELECT run_id, sequence, role, content, created_at
                FROM agent_messages
                WHERE user_id = %s
                    AND thread_id = %s
                    AND sequence = ANY(%s)
                    AND role IN ('user', 'assistant', 'tool_call', 'tool_callback')
                ORDER BY sequence DESC, message_order ASC, id ASC
                """,
                (user_id, thread_id, sequence_values),
            ).fetchall()

            # One ordered read per page. Live runs are replayed by the SSE subscription.
            events = conn.execute(
                """
                SELECT e.run_id, e.event, e.data
                FROM agent_run_events e JOIN agent_runs r ON r.run_id = e.run_id
                WHERE r.user_id = %s AND r.thread_id = %s AND e.run_id = ANY(%s)
                  AND r.status IN ('completed', 'failed', 'cancelled')
                  AND e.event IN ('message.delta', 'tool.call.started', 'tool.call.completed',
                                  'tool.call.failed', 'artifact.created', 'run.failed')
                ORDER BY e.run_id, e.sequence
                """,
                (user_id, thread_id, list({row["run_id"] for row in messages})),
            ).fetchall()

        timelines: dict[str, list[dict[str, Any]]] = {}
        for row in events:
            timeline = timelines.setdefault(row["run_id"], [])
            event, data = row["event"], row["data"]
            if event == "message.delta" and timeline and timeline[-1]["event"] == event:
                timeline[-1]["data"]["text"] += data["text"]
            else:
                timeline.append({"event": event, "data": data})

        grouped: dict[int, list[dict[str, Any]]] = {}
        for message in messages:
            grouped.setdefault(message["sequence"], []).append(message)

        conversations = []
        for sequence in sequence_values:
            items = grouped.get(sequence, [])
            user_msg = next((item for item in items if item["role"] == "user"), None)
            assistant_msg = next((item for item in items if item["role"] == "assistant"), None)
            first = items[0] if items else {"run_id": ""}
            conversations.append(
                {
                    "message_id": f"conversation_{sequence:03d}",
                    "run_id": first["run_id"],
                    "sequence": sequence,
                    "user": self._message_side(user_msg),
                    "assistant": self._message_side(assistant_msg),
                    "events": timelines.get(first["run_id"], []),
                    "tool_messages": [
                        {"role": item["role"], **self._message_side(item)}
                        for item in items
                        if item["role"] in {"tool_call", "tool_callback"}
                    ],
                }
            )
        return conversations, int(total)

    def checkpoint_thread_id(self, user_id: str, thread_id: str, context_version: int) -> str:
        return f"{user_id}:{thread_id}:v{context_version}"

    def connection(self):
        if self.pool is None:
            self.start()
        if self.pool is None:
            raise RuntimeError("business store is not started")
        return self.pool.connection()

    @staticmethod
    def _message_side(message: dict[str, Any] | None) -> dict[str, Any] | None:
        if not message:
            return None
        return {"content": message["content"], "created_at": message["created_at"]}


business_store = BusinessStore(get_settings())
