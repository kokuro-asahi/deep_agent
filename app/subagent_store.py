"""Durable queue shared by API processes and local DeepAgents workers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from psycopg.types.json import Jsonb


TERMINAL = {"completed", "failed", "cancelled"}
PUBLIC_FIELDS = (
    "task_id", "thread_id", "parent_run_id", "tool_call_id", "context_version", "agent_name", "instructions",
    "status", "progress", "result", "error", "todos", "usage", "artifacts", "files",
    "created_at", "started_at", "updated_at", "completed_at",
)


def public_task(row: dict[str, Any]) -> dict[str, Any]:
    task = {key: row[key] for key in PUBLIC_FIELDS if key in row}
    if row.get("monitor"):
        now = datetime.now(timezone.utc)
        task["monitor"] = {**row["monitor"], "observed_at_ms": int(now.timestamp() * 1000)}
        if row["status"] == "running" and row.get("lease_until"):
            task["monitor"]["lease_valid"] = row["lease_until"] > now
    return task


def setup_subagents(conn) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS agent_subtasks (
            task_id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            thread_id TEXT NOT NULL,
            parent_run_id TEXT,
            tool_call_id TEXT,
            context_version INTEGER NOT NULL,
            agent_name TEXT NOT NULL,
            instructions TEXT NOT NULL,
            role_prompt TEXT NOT NULL DEFAULT '',
            active_skill_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
            status TEXT NOT NULL CHECK (status IN
                ('pending', 'running', 'cancelling', 'completed', 'failed', 'cancelled')),
            progress TEXT NOT NULL DEFAULT '等待执行',
            result TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '',
            todos JSONB NOT NULL DEFAULT '[]'::jsonb,
            usage JSONB NOT NULL DEFAULT '{}'::jsonb,
            artifacts JSONB NOT NULL DEFAULT '[]'::jsonb,
            worker_id TEXT,
            lease_until TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ
        )
    """)
    conn.execute("ALTER TABLE agent_subtasks ADD COLUMN IF NOT EXISTS tool_call_id TEXT")
    conn.execute("ALTER TABLE agent_subtasks ADD COLUMN IF NOT EXISTS started_at TIMESTAMPTZ")
    conn.execute("ALTER TABLE agent_subtasks ADD COLUMN IF NOT EXISTS sandbox_worker_id TEXT")
    conn.execute("ALTER TABLE agent_subtasks ADD COLUMN IF NOT EXISTS files JSONB NOT NULL DEFAULT '[]'::jsonb")
    conn.execute("ALTER TABLE agent_subtasks ADD COLUMN IF NOT EXISTS monitor JSONB NOT NULL DEFAULT '{}'::jsonb")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_subtasks_call ON agent_subtasks (user_id, thread_id, context_version, parent_run_id, tool_call_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subtasks_thread ON agent_subtasks (user_id, thread_id, context_version, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subtasks_queue ON agent_subtasks (status, created_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_subtasks_parent ON agent_subtasks (parent_run_id, status)")


class SubagentStore:
    def connection(self):
        from app.business_store import business_store

        return business_store.connection()

    def enqueue(self, scope: dict, agent_name: str, instructions: str) -> dict:
        with self.connection() as conn:
            thread = conn.execute("""
                SELECT context_version FROM agent_threads WHERE user_id=%s AND thread_id=%s FOR UPDATE
            """, (scope["user_id"], scope["thread_id"])).fetchone()
            if not thread or thread["context_version"] != scope["context_version"]:
                raise ValueError("会话不存在或上下文已重置，请在当前会话重新分派")
            if scope.get("run_id"):
                parent = conn.execute("SELECT status FROM agent_runs WHERE run_id=%s FOR UPDATE",
                                      (scope["run_id"],)).fetchone()
                if parent and parent["status"] != "running":
                    raise ValueError("父运行已结束或正在停止，不能再分派子任务")
            if scope.get("tool_call_id"):
                existing = conn.execute("""
                    SELECT * FROM agent_subtasks WHERE user_id=%s AND thread_id=%s AND context_version=%s
                    AND parent_run_id=%s AND tool_call_id=%s
                """, (scope["user_id"], scope["thread_id"], scope["context_version"], scope.get("run_id"), scope["tool_call_id"])).fetchone()
                if existing:
                    return existing
            row = conn.execute("""
                INSERT INTO agent_subtasks (task_id, user_id, thread_id, parent_run_id, tool_call_id, context_version,
                    agent_name, instructions, role_prompt, active_skill_ids, sandbox_worker_id, lease_until, status)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,
                    CASE WHEN %s::text IS NOT NULL THEN now()+interval '30 seconds' END,'pending') RETURNING *
            """, (f"sub_{uuid4().hex}", scope["user_id"], scope["thread_id"], scope.get("run_id"),
                  scope.get("tool_call_id"), scope["context_version"], agent_name, instructions, scope.get("role_prompt", ""),
                  Jsonb(scope.get("active_skill_ids", [])), scope.get("sandbox_worker_id"),
                  scope.get("sandbox_worker_id"))).fetchone()
            conn.commit()
            return row

    def list(self, user_id: str, thread_id: str, context_version: int, limit: int = 100) -> list[dict]:
        with self.connection() as conn:
            return conn.execute("""
                SELECT * FROM agent_subtasks WHERE user_id=%s AND thread_id=%s AND context_version=%s
                ORDER BY created_at DESC, task_id DESC LIMIT %s
            """, (user_id, thread_id, context_version, limit)).fetchall()

    def get(self, user_id: str, thread_id: str, context_version: int, task_id: str) -> dict | None:
        with self.connection() as conn:
            return conn.execute("""
                SELECT * FROM agent_subtasks WHERE user_id=%s AND thread_id=%s AND context_version=%s AND task_id=%s
            """, (user_id, thread_id, context_version, task_id)).fetchone()

    def claim(self, worker_id: str, concurrency: int) -> dict | None:
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks s SET status='cancelled', progress='会话已失效',
                    completed_at=now(), updated_at=now()
                WHERE status='pending' AND NOT EXISTS (
                    SELECT 1 FROM agent_threads t
                    WHERE t.user_id=s.user_id AND t.thread_id=s.thread_id
                    AND t.context_version=s.context_version)
            """)
            # Never replay interrupted work: tools may already have external effects.
            conn.execute("""
                UPDATE agent_subtasks SET status=CASE WHEN status='cancelling' THEN 'cancelled' ELSE 'failed' END,
                    error='执行进程中断，任务未完成', progress='执行已中断', completed_at=now(), updated_at=now()
                WHERE status IN ('running','cancelling') AND lease_until < now()
            """)
            conn.execute("""
                UPDATE agent_subtasks s SET status='failed', error='父运行已结束，沙箱任务未执行',
                    progress='执行已中断', completed_at=now(), updated_at=now()
                WHERE status='pending' AND sandbox_worker_id IS NOT NULL AND (lease_until < now() OR NOT EXISTS (
                    SELECT 1 FROM agent_session_runs r WHERE r.user_id=s.user_id
                    AND r.thread_id=s.thread_id AND r.run_id=s.parent_run_id))
            """)
            # Choose the oldest eligible task, skipping users already at capacity.
            # Lock one user per transaction. Recheck with a fresh READ COMMITTED
            # snapshot after any concurrent claim for that user commits.
            while True:
                candidate = conn.execute("""
                    SELECT task_id, user_id FROM agent_subtasks WHERE status='pending'
                    AND (sandbox_worker_id IS NULL OR sandbox_worker_id=%s)
                    AND user_id NOT IN (
                        SELECT user_id FROM agent_subtasks WHERE status IN ('running', 'cancelling')
                        GROUP BY user_id HAVING count(*) >= %s
                    )
                    ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1
                """, (worker_id, concurrency)).fetchone()
                if not candidate:
                    conn.commit()
                    return None
                conn.execute("SELECT pg_advisory_xact_lock('agent_subtasks'::regclass::int, hashtext(%s))",
                             (candidate["user_id"],))
                row = conn.execute("""
                    UPDATE agent_subtasks SET status='running', progress='正在执行', worker_id=%s,
                        lease_until=clock_timestamp()+interval '30 seconds',
                        started_at=clock_timestamp(), updated_at=clock_timestamp()
                    WHERE task_id=%s AND (SELECT count(*) FROM agent_subtasks
                        WHERE user_id=%s AND status IN ('running', 'cancelling')) < %s
                    RETURNING *
                """, (worker_id, candidate["task_id"], candidate["user_id"], concurrency)).fetchone()
                conn.commit()
                if row:
                    return row

    def heartbeat(self, worker_id: str, live_ids: list[str]) -> list[dict]:
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET lease_until=now()+interval '30 seconds'
                WHERE status='pending' AND sandbox_worker_id=%s AND lease_until>now()
            """, (worker_id,))
            conn.execute("""
                UPDATE agent_subtasks s SET status='cancelling', progress='会话已失效，正在停止', updated_at=now()
                WHERE worker_id=%s AND status='running' AND NOT EXISTS (
                    SELECT 1 FROM agent_threads t
                    WHERE t.user_id=s.user_id AND t.thread_id=s.thread_id
                    AND t.context_version=s.context_version)
            """, (worker_id,))
            rows = conn.execute("""
                UPDATE agent_subtasks SET lease_until=now()+interval '30 seconds'
                WHERE worker_id=%s AND task_id=ANY(%s::text[])
                AND status IN ('running','cancelling') RETURNING task_id, status
            """, (worker_id, live_ids)).fetchall()
            conn.commit()
            return rows

    def progress(self, task_id: str, worker_id: str, progress: str, todos: list, usage: dict) -> None:
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET progress=%s, todos=%s, usage=%s, updated_at=now()
                WHERE task_id=%s AND worker_id=%s AND status='running' AND lease_until > now()
            """, (progress, Jsonb(todos), Jsonb(usage), task_id, worker_id))
            conn.commit()

    def save_monitor(self, task_id: str, worker_id: str, snapshot: dict) -> None:
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET monitor=%s
                WHERE task_id=%s AND worker_id=%s AND status='running' AND lease_until > now()
            """, (Jsonb(snapshot), task_id, worker_id))
            conn.commit()

    def finish(self, task_id: str, worker_id: str, status: str, result: str = "", error: str = "",
               usage: dict | None = None, artifacts: list | None = None, files: list | None = None,
               monitor: dict | None = None) -> None:
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET status=CASE WHEN status='cancelling' THEN 'cancelled' ELSE %s END,
                    progress=CASE WHEN status='cancelling' THEN '已取消' ELSE %s END,
                    result=CASE WHEN status='cancelling' THEN '' ELSE %s END,
                    error=CASE WHEN status='cancelling' THEN '' ELSE %s END,
                    usage=%s, artifacts=%s, files=CASE WHEN status='cancelling' THEN '[]'::jsonb ELSE %s END,
                    monitor=COALESCE(%s, monitor),
                    completed_at=now(), updated_at=now()
                WHERE task_id=%s AND worker_id=%s AND status IN ('running','cancelling')
            """, (status, {"completed": "已完成", "failed": "执行失败", "cancelled": "已取消"}[status],
                  result, error, Jsonb(usage or {}), Jsonb(artifacts or []), Jsonb(files or []),
                  Jsonb(monitor) if monitor is not None else None, task_id, worker_id))
            conn.commit()

    def check_workspace_access(self, scope: dict) -> None:
        with self.connection() as conn:
            row = conn.execute("""
                SELECT s.task_id FROM agent_subtasks s
                JOIN agent_threads t ON t.user_id=s.user_id AND t.thread_id=s.thread_id
                WHERE s.task_id=%s AND s.user_id=%s AND s.thread_id=%s AND s.context_version=%s
                AND s.parent_run_id=%s AND s.worker_id=%s AND s.sandbox_worker_id=%s
                AND s.status='running' AND s.lease_until>now()
                AND t.context_version=s.context_version
            """, (scope["task_id"], scope["user_id"], scope["thread_id"], scope["context_version"],
                  scope["run_id"], scope["worker_id"], scope["worker_id"])).fetchone()
            if not row:
                raise PermissionError("子任务已停止、上下文已失效或沙箱范围不匹配")

    def stop_sandbox_parent(self, run_id: str, worker_id: str) -> None:
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET
                    status=CASE WHEN status='pending' THEN 'cancelled' ELSE 'cancelling' END,
                    progress='父运行已结束，正在停止', updated_at=now(),
                    completed_at=CASE WHEN status='pending' THEN now() ELSE completed_at END
                WHERE parent_run_id=%s AND sandbox_worker_id=%s AND status IN ('pending','running')
            """, (run_id, worker_id))
            conn.commit()

    def cancelling_parent_tasks(self, run_id):
        """Reap abandoned leases while waiting for every worker to acknowledge."""
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET status='cancelled', progress='已取消',
                    completed_at=now(), updated_at=now()
                WHERE parent_run_id=%s AND status='cancelling' AND lease_until < now()
            """, (run_id,))
            active = conn.execute("""
                SELECT 1 FROM agent_subtasks WHERE parent_run_id=%s
                AND status IN ('pending','running','cancelling') LIMIT 1
            """, (run_id,)).fetchone()
            conn.commit()
            return bool(active)

    def finish_sandbox_parent(self, run_id: str, worker_id: str) -> None:
        # A task cancelled before its coroutine starts cannot run execute's
        # exception handler. Finalize those rows after all local work drains.
        with self.connection() as conn:
            conn.execute("""
                UPDATE agent_subtasks SET status='cancelled', progress='已取消', result='', error='',
                    files='[]'::jsonb, completed_at=now(), updated_at=now()
                WHERE parent_run_id=%s AND sandbox_worker_id=%s AND status='cancelling'
            """, (run_id, worker_id))
            conn.commit()


subagent_store = SubagentStore()
