"""Persist Wan job ownership and service affinity across turns and API restarts."""

from uuid import uuid4

from psycopg.types.json import Jsonb


def setup_video_jobs(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_video_jobs (
            task_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            base_url TEXT NOT NULL,
            video_id TEXT,
            status TEXT NOT NULL,
            details JSONB NOT NULL DEFAULT '{}'::jsonb,
            delivery JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_video_jobs_thread "
                 "ON agent_video_jobs (user_id, thread_id, created_at DESC)")


class VideoJobStore:
    def connection(self):
        from app.business_store import business_store
        return business_store.connection()

    def reserve(self, scope, kind, base_url):
        with self.connection() as conn:
            # One in-flight job per service in this conversation. This also
            # prevents duplicate submissions from concurrent/replayed tool calls.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         (f"wan:{scope['user_id']}:{scope['thread_id']}:{kind}",))
            args = (scope["user_id"], scope["thread_id"], kind)
            existing = conn.execute("""
                SELECT * FROM agent_video_jobs WHERE user_id=%s AND thread_id=%s AND kind=%s
                AND status IN ('submitting', 'unknown', 'queued', 'processing')
                ORDER BY created_at DESC LIMIT 1
            """, args).fetchone()
            if existing:
                return existing, False
            row = conn.execute("""
                INSERT INTO agent_video_jobs (task_id, user_id, thread_id, kind, base_url, status)
                VALUES (%s,%s,%s,%s,%s,'submitting') RETURNING *
            """, ("wan_" + uuid4().hex, *args, base_url)).fetchone()
            conn.commit()
            return row, True

    def get(self, scope, task_id):
        with self.connection() as conn:
            row = conn.execute("""
                SELECT * FROM agent_video_jobs WHERE user_id=%s AND thread_id=%s AND task_id=%s
            """, (scope["user_id"], scope["thread_id"], task_id)).fetchone()
            if not row:
                raise ValueError("当前会话中未找到该视频任务，请先不传 task_id 查询已有任务")
            return row

    def list(self, scope):
        with self.connection() as conn:
            return conn.execute("""
                SELECT * FROM agent_video_jobs WHERE user_id=%s AND thread_id=%s
                ORDER BY created_at DESC LIMIT 20
            """, (scope["user_id"], scope["thread_id"])).fetchall()

    def update(self, scope, task_id, *, status, video_id=None, details=None, delivery=None):
        with self.connection() as conn:
            row = conn.execute("""
                UPDATE agent_video_jobs SET status=%s, video_id=COALESCE(%s,video_id),
                    details=COALESCE(%s,details), delivery=COALESCE(%s,delivery), updated_at=now()
                WHERE user_id=%s AND thread_id=%s AND task_id=%s RETURNING *
            """, (status, video_id, Jsonb(details) if details is not None else None,
                  Jsonb(delivery) if delivery is not None else None,
                  scope["user_id"], scope["thread_id"], task_id)).fetchone()
            if not row:
                raise ValueError("当前会话中未找到该视频任务")
            conn.commit()
            return row
