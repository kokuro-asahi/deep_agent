"""Cross-process Run admission, backed by a live PostgreSQL advisory lock.

A dedicated autocommit connection owns the lock, so a crashed process cannot
leave a permanent busy flag. Persistent ownership records detect interrupted
Runs, whose old sandbox must be retired before the next Run can write to COS.
"""

import asyncio
import json
import logging
import threading
from uuid import uuid4

import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row

from app.sandbox.locks import SandboxOperations
from app.errors import AppError, ErrorCode, error_info, raise_thread_not_found


logger = logging.getLogger(__name__)
_guards = {}
_registry_lock = threading.Lock()


def parent_model_options(run_id, user_id, thread_id):
    """Look up the owning run without copying credentials to persistent task state."""
    with _registry_lock:
        guard = _guards.get(run_id)
        if guard is None:
            return None
        if guard.closed or guard.failure or (guard.user_id, guard.thread_id) != (user_id, thread_id):
            return None
        return guard.model_options.copy()


def get_run_guard(scope):
    with _registry_lock:
        guard = _guards.get(scope.get("run_id"))
    if guard is None or (guard.user_id, guard.thread_id) != (scope.get("user_id"), scope.get("thread_id")):
        raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "缺少有效的主 Agent 执行上下文")
    guard.check()
    return guard


class RunGuard:
    def __init__(self, business, user_id, thread_id, *, connect=None):
        self.business = business
        self.user_id, self.thread_id = user_id, thread_id
        self.run_id = f"run_{uuid4().hex}"
        self.connect = connect or (lambda: psycopg.connect(
            business.database_uri(), autocommit=True, row_factory=dict_row, connect_timeout=5,
        ))
        self.conn = None
        self.operations = SandboxOperations()
        self.lifecycle_lock = threading.Lock()
        self.handle_users = 0
        self.db_lock = threading.RLock()
        self.heartbeat_task = None
        self.failure = None
        self.interrupted_run_id = None
        self.handle = None
        self.used_sandbox = False
        self.closed = False
        self.thread = None
        self.skill_upload = None
        self.model_options = {}

    @property
    def scope(self):
        return {"user_id": self.user_id, "thread_id": self.thread_id, "run_id": self.run_id}

    def open(self):
        self.conn = self.connect()
        try:
            key = json.dumps([self.user_id, self.thread_id], ensure_ascii=True)
            row = self.conn.execute("SELECT pg_try_advisory_lock(hashtextextended(%s, 731420)) AS acquired", (key,)).fetchone()
            if not row["acquired"]:
                raise HTTPException(409, detail={"error": error_info(ErrorCode.SESSION_BUSY)})
            # A delete can win admission after the service's initial thread read.
            if not self.conn.execute("SELECT 1 FROM agent_threads WHERE user_id=%s AND thread_id=%s",
                                     (self.user_id, self.thread_id)).fetchone():
                raise_thread_not_found()
            previous = self.conn.execute("SELECT run_id FROM agent_session_runs WHERE user_id=%s AND thread_id=%s",
                                         (self.user_id, self.thread_id)).fetchone()
            self.interrupted_run_id = previous["run_id"] if previous else None
            self.conn.execute("""
                INSERT INTO agent_session_runs(user_id,thread_id,run_id) VALUES (%s,%s,%s)
                ON CONFLICT (user_id,thread_id) DO UPDATE SET run_id=EXCLUDED.run_id, started_at=now()
            """, (self.user_id, self.thread_id, self.run_id))
            with _registry_lock:
                _guards[self.run_id] = self
            return self
        except BaseException:
            self.conn.close()
            self.conn = None
            raise

    def check(self):
        if self.closed or self.failure:
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "执行锁或沙箱保活已失效，本次执行停止", True)
        with self.db_lock:
            if self.conn is None or self.conn.closed:
                raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "会话执行锁连接已断开", True)
            row = self.conn.execute("SELECT run_id FROM agent_session_runs WHERE user_id=%s AND thread_id=%s",
                                    (self.user_id, self.thread_id)).fetchone()
            if row is None or row["run_id"] != self.run_id:
                raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "会话执行锁已失效", True)

    async def start_heartbeat(self, manager=None):
        interval = min(15, manager.settings.sandbox_ttl_seconds / 4) if manager else 15

        async def heartbeat():
            while True:
                await asyncio.sleep(interval)
                try:
                    await asyncio.to_thread(self.check)
                    if manager and self.used_sandbox:
                        await asyncio.to_thread(manager.heartbeat, self)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    # Do not release the lock while a sync invoke/remote command
                    # may still be unwinding. New sandbox dispatches fail check().
                    self.failure = True
                    logger.exception("Run heartbeat failed: %s", self.run_id)
                    return

        self.heartbeat_task = asyncio.create_task(heartbeat(), name=f"heartbeat-{self.run_id}")

    async def finish(self, manager=None):
        if self.closed:
            return
        clean = True
        try:
            if manager:
                from app.agent import join_thread
                await join_thread(manager.finish_run, self)
        except Exception:
            clean = False
            logger.exception("Sandbox cleanup incomplete for %s", self.run_id)
            raise
        finally:
            # Keep the instance alive through file flushing as well as through
            # the model/tool loop, including failure and disconnect cleanup.
            if self.heartbeat_task:
                self.heartbeat_task.cancel()
                await asyncio.gather(self.heartbeat_task, return_exceptions=True)
                self.heartbeat_task = None
            await asyncio.to_thread(self.close, clean)

    def close(self, clean=True):
        if self.closed:
            return
        self.closed = True
        with _registry_lock:
            _guards.pop(self.run_id, None)
            self.model_options.clear()
        if self.conn:
            try:
                if clean:
                    self.conn.execute("""
                        UPDATE agent_runs SET status='failed', completed_at=now(),
                            error='{"code":"AGENT_RUN_FAILED","message":"执行已中断","retryable":false}'::jsonb
                        WHERE run_id=%s AND status='running'
                    """, (self.run_id,))
                    self.conn.execute("DELETE FROM agent_session_runs WHERE user_id=%s AND thread_id=%s AND run_id=%s",
                                      (self.user_id, self.thread_id, self.run_id))
            finally:
                self.conn.close()
                self.conn = None
