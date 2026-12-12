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
    conn.execute("ALTER TABLE agent_video_jobs ADD COLUMN IF NOT EXISTS request_key TEXT")
    conn.execute("ALTER TABLE agent_video_jobs ADD COLUMN IF NOT EXISTS request_hash TEXT")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_video_jobs_request "
                 "ON agent_video_jobs (user_id, thread_id, kind, request_key) "
                 "WHERE request_key IS NOT NULL")


class VideoCapacityError(RuntimeError):
    def __init__(self, task_ids, capacity):
        self.task_ids = task_ids
        self.capacity = capacity
        super().__init__("视频生成并发槽位已满")


class VideoJobStore:
    def connection(self):
        from app.business_store import business_store
        return business_store.connection()

    def reserve(self, scope, kind, base_url, *, service_urls=None, concurrency=1,
                request_key=None, request_hash=None):
        with self.connection() as conn:
            # Serialize allocation for this conversation, including across API processes.
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                         (f"wan:{scope['user_id']}:{scope['thread_id']}:{kind}",))
            args = (scope["user_id"], scope["thread_id"], kind)
            if request_key is not None:
                existing = conn.execute("""
                    SELECT * FROM agent_video_jobs
                    WHERE user_id=%s AND thread_id=%s AND kind=%s AND request_key=%s
                """, (*args, request_key)).fetchone()
                if existing:
                    if existing["request_hash"] != request_hash:
                        raise ValueError("request_key 已用于不同的素材或参数；新版本请使用新的镜头尝试标识")
                    return existing, False
            active = conn.execute("""
                SELECT * FROM agent_video_jobs WHERE user_id=%s AND thread_id=%s AND kind=%s
                AND status IN ('submitting', 'unknown', 'queued', 'processing')
                ORDER BY created_at DESC
            """, args).fetchall()
            # Calls without a key retain the previous single-job deduplication behavior.
            if request_key is None and active:
                return active[0], False
            if len(active) >= concurrency:
                raise VideoCapacityError([row["task_id"] for row in active], concurrency)
            services = service_urls or (base_url,)
            selected = min(services, key=lambda url: sum(row["base_url"] == url for row in active))
            row = conn.execute("""
                INSERT INTO agent_video_jobs
                    (task_id, user_id, thread_id, kind, base_url, status, request_key, request_hash)
                VALUES (%s,%s,%s,%s,%s,'submitting',%s,%s) RETURNING *
            """, ("wan_" + uuid4().hex, *args, selected, request_key, request_hash)).fetchone()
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
                ORDER BY (status IN ('submitting', 'unknown', 'queued', 'processing')) DESC,
                         created_at DESC LIMIT 20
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
