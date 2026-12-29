"""Lazy creation and sliding TTL; never store a session handle in a graph."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import logging

from app.errors import AppError, ErrorCode
from app.run_guard import get_run_guard
from app.sandbox.provider import SandboxMissing, TencentProvider
from app.sandbox.store import SandboxStore


logger = logging.getLogger(__name__)


def session_storage_key(user_id, thread_id):
    # Unambiguous encoding and opaque keys; user input cannot inject a COS path.
    source = json.dumps([user_id, thread_id], ensure_ascii=True, separators=(",", ":"))
    return "session-" + hashlib.sha256(source.encode()).hexdigest()


class SandboxManager:
    def __init__(self, settings, *, store=None, provider=None):
        self.settings = settings
        self.store = store or SandboxStore()
        self.provider = provider or TencentProvider(settings)

    def _retire(self, scope, row):
        if row and row["sandbox_id"] and row["status"] != "absent":
            if row["domain"] != self.settings.sandbox_domain:
                raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "沙箱接入域名已改变，请先清理原域名的会话实例")
            self.provider.kill(row["sandbox_id"])
            self.store.state(scope, row["sandbox_id"], "absent")

    def recover_interrupted(self, guard):
        """A stale owner record means we cannot assume its remote writes ended."""
        if guard.interrupted_run_id:
            self._retire(guard.scope, self.store.get(guard.user_id, guard.thread_id))
            with self.store.connection() as conn:
                conn.execute("""
                    UPDATE agent_runs SET status='failed', completed_at=now(),
                        error='{"code":"AGENT_RUN_FAILED","message":"执行进程中断","retryable":false}'::jsonb
                    WHERE run_id=%s AND status='running'
                """, (guard.interrupted_run_id,))
                conn.commit()

    def _ensure(self, guard, skill_files):
        guard.check()
        scope = guard.scope
        row = self.store.get(guard.user_id, guard.thread_id)
        if row and row["status"] in {"initializing", "uncertain"}:
            self._retire(scope, row)
            row = None
        if row and row["sandbox_id"] and row["status"] != "absent":
            if (row["domain"], row["template"]) != (self.settings.sandbox_domain, self.settings.sandbox_template):
                raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "Session 的沙箱配置已改变，请先清理原实例")
            started = datetime.now(timezone.utc)
            try:
                handle = guard.handle or self.provider.connect(row["sandbox_id"])
                self.provider.renew(row["sandbox_id"])
            except SandboxMissing:
                self.store.state(scope, row["sandbox_id"], "absent")
                guard.handle = None
            else:
                self.store.renewed(scope, row["sandbox_id"], self.settings.sandbox_ttl_seconds, started_at=started)
                guard.handle, guard.used_sandbox = handle, True
                return handle

        # Public Sessions use server-generated, globally unique thread UUIDs;
        # callers cannot create a Session with an arbitrary existing ID.
        key = row["storage_key"] if row else guard.thread_id
        handle = self.provider.create(key)
        try:
            # Save the ID before initialization so interrupted setup can be
            # retired on retry. Unacknowledged create requests have finite TTL.
            self.store.bind(scope, handle.sandbox_id, key, self.settings.sandbox_template, self.settings.sandbox_domain)
            guard.handle, guard.used_sandbox = handle, True
            # The authenticated Run owns the entire selection, even when the
            # first operation is a single renderer or a child task.
            plan = getattr(guard, "skill_upload", None)
            self.provider.initialize(handle, plan if plan is not None else skill_files)
            started = datetime.now(timezone.utc)
            self.provider.renew(handle.sandbox_id)
            self.store.renewed(scope, handle.sandbox_id, self.settings.sandbox_ttl_seconds,
                               started_at=started)
            logger.info("Created session sandbox %s for run %s", handle.sandbox_id, guard.run_id)
            return handle
        except BaseException:
            try:
                self.provider.kill(handle.sandbox_id)
                self.store.state(scope, handle.sandbox_id, "absent")
            except Exception:
                logger.exception("Could not retire incomplete sandbox %s", handle.sandbox_id)
            guard.handle = None
            raise

    @contextmanager
    def operation(self, scope, skill_files=(), *, path=None, write=True):
        guard = get_run_guard(scope)
        with guard.operations.hold(limit=self.settings.sandbox_max_concurrency, path=path, write=write) as nested:
            if guard.operations.finished:
                raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "本次沙箱执行已结束")
            if nested:
                yield guard.handle
                return
            try:
                # Pin the instance until all overlapping operations have left.
                # Only the first entrant may renew, replace or initialize it.
                with guard.lifecycle_lock:
                    if guard.handle_users:
                        guard.check()
                        handle = guard.handle
                    else:
                        handle = self._ensure(guard, skill_files)
                    guard.handle_users += 1
                try:
                    yield handle
                    guard.check()
                finally:
                    with guard.lifecycle_lock:
                        guard.handle_users -= 1
            except AppError:
                raise
            except Exception as exc:
                # Never echo SDK exception text: it can include signed URLs.
                logger.exception("Sandbox operation failed for run %s", guard.run_id)
                raise AppError(ErrorCode.SANDBOX_UNAVAILABLE,
                               "沙箱操作未完成，请检查服务日志；执行命令不会自动重试", False) from exc

    def heartbeat(self, guard):
        # This control-plane call intentionally does not wait on operations:
        # a long command must not prevent its own instance from being renewed.
        row = self.store.get(guard.user_id, guard.thread_id)
        if not row or row["status"] not in {"running", "initializing"}:
            return
        remaining = (row["expires_at"] - datetime.now(timezone.utc)).total_seconds() if row["expires_at"] else 0
        if remaining > self.settings.sandbox_ttl_seconds / 2:
            return
        started = datetime.now(timezone.utc)
        self.provider.renew(row["sandbox_id"])
        self.store.renewed(guard.scope, row["sandbox_id"], self.settings.sandbox_ttl_seconds,
                           used=False, started_at=started, ready=False)

    def finish_run(self, guard):
        with guard.operations.hold():
            guard.operations.finished = True
            if guard.handle is not None:
                try:
                    # No detached shell processes are allowed to keep mutating
                    # a workspace after a Run has returned.
                    processes = guard.handle.commands.list(request_timeout=30)
                    for process in processes:
                        guard.handle.commands.kill(process.pid, request_timeout=30)
                    self.provider.flush(guard.handle)
                    if processes:
                        self._retire(guard.scope, self.store.get(guard.user_id, guard.thread_id))
                except Exception:
                    self.store.state(guard.scope, guard.handle.sandbox_id, "uncertain")
                    raise
                finally:
                    guard.handle = None
