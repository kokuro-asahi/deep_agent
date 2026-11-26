"""Durable sandbox identity; cloud TTL is authoritative for instance expiry."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone


def setup_sandbox_tables(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_session_runs (
            user_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, thread_id),
            FOREIGN KEY (user_id, thread_id) REFERENCES agent_threads(user_id, thread_id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_session_sandboxes (
            user_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            sandbox_id TEXT,
            status TEXT NOT NULL DEFAULT 'absent'
                CHECK (status IN ('absent', 'initializing', 'running', 'uncertain')),
            storage_key TEXT NOT NULL,
            template TEXT NOT NULL,
            domain TEXT NOT NULL,
            expires_at TIMESTAMPTZ,
            last_used_at TIMESTAMPTZ,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (user_id, thread_id),
            FOREIGN KEY (user_id, thread_id) REFERENCES agent_threads(user_id, thread_id)
        )
    """)
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_session_sandbox_id ON agent_session_sandboxes(domain, sandbox_id) WHERE sandbox_id IS NOT NULL")


class SandboxStore:
    def __init__(self, business=None):
        if business is None:
            from app.business_store import business_store
            business = business_store
        self.business = business

    def get(self, user_id, thread_id):
        with self.business.connection() as conn:
            return conn.execute("SELECT * FROM agent_session_sandboxes WHERE user_id=%s AND thread_id=%s",
                                (user_id, thread_id)).fetchone()

    def bind(self, scope, sandbox_id, storage_key, template, domain):
        with self.business.connection() as conn:
            conn.execute("""
                INSERT INTO agent_session_sandboxes
                    (user_id, thread_id, sandbox_id, storage_key, template, domain, status)
                VALUES (%s,%s,%s,%s,%s,%s,'initializing')
                ON CONFLICT (user_id,thread_id) DO UPDATE SET sandbox_id=EXCLUDED.sandbox_id,
                    storage_key=EXCLUDED.storage_key, template=EXCLUDED.template,
                    domain=EXCLUDED.domain, status='initializing', updated_at=now()
            """, (scope["user_id"], scope["thread_id"], sandbox_id, storage_key, template, domain))
            conn.commit()

    def renewed(self, scope, sandbox_id, ttl, *, used=True, started_at=None, ready=True):
        # Start before the API call so this estimate never adds network latency
        # to the remaining lifetime. The provider remains the source of truth.
        deadline = (started_at or datetime.now(timezone.utc)) + timedelta(seconds=ttl)
        with self.business.connection() as conn:
            conn.execute("""
                UPDATE agent_session_sandboxes SET status=CASE WHEN %s THEN 'running' ELSE status END, expires_at=%s,
                    last_used_at=CASE WHEN %s THEN now() ELSE last_used_at END, updated_at=now()
                WHERE user_id=%s AND thread_id=%s AND sandbox_id=%s
            """, (ready, deadline, used, scope["user_id"], scope["thread_id"], sandbox_id))
            conn.commit()

    def state(self, scope, sandbox_id, status):
        with self.business.connection() as conn:
            conn.execute("""
                UPDATE agent_session_sandboxes SET status=%s, updated_at=now()
                WHERE user_id=%s AND thread_id=%s AND sandbox_id=%s
            """, (status, scope["user_id"], scope["thread_id"], sandbox_id))
            conn.commit()

    @contextmanager
    def connection(self):
        with self.business.connection() as conn:
            yield conn
