"""Real SQL validation in a disposable schema; no production table changes."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.business_store import BusinessStore
from app.config import get_settings
from app.subagent_store import SubagentStore, setup_subagents


@pytest.fixture
def queue_database(request, monkeypatch):
    if not request.config.getoption("--subagent-postgres"):
        pytest.skip("Use --subagent-postgres for isolated queue SQL tests")
    schema = f"subagent_test_{uuid4().hex}"
    uri = BusinessStore(get_settings()).database_uri()
    with psycopg.connect(uri, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            with ConnectionPool(uri, min_size=1, max_size=5, kwargs={
                "row_factory": dict_row, "options": f"-csearch_path={schema}", "connect_timeout": 5,
            }) as pool:
                queue = SubagentStore()
                monkeypatch.setattr(queue, "connection", pool.connection)
                with pool.connection() as conn:
                    conn.execute("CREATE TABLE agent_threads (user_id TEXT, thread_id TEXT, context_version INTEGER, PRIMARY KEY(user_id, thread_id))")
                    conn.execute("CREATE TABLE agent_runs (run_id TEXT PRIMARY KEY, status TEXT)")
                    conn.execute("CREATE TABLE agent_session_runs (user_id TEXT, thread_id TEXT, run_id TEXT)")
                    conn.execute("INSERT INTO agent_threads VALUES ('alice','chat',1), ('bob','chat',1)")
                    setup_subagents(conn)
                    setup_subagents(conn)
                    conn.commit()
                yield queue, pool
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


SCOPE = {"user_id": "alice", "thread_id": "chat", "context_version": 1, "active_skill_ids": []}


def test_native_task_call_id_is_idempotent(queue_database):
    queue, pool = queue_database
    scope = {**SCOPE, "run_id": "parent", "tool_call_id": "native_call"}
    first = queue.enqueue(scope, "general-purpose", "写作任务")
    repeated = queue.enqueue(scope, "general-purpose", "写作任务")
    assert first["task_id"] == repeated["task_id"]
    assert len(queue.list("alice", "chat", 1)) == 1


def test_atomic_claims_and_ownership(queue_database):
    queue, pool = queue_database
    first = queue.enqueue(SCOPE, "general-purpose", "任务一")
    queue.enqueue(SCOPE, "general-purpose", "任务二")
    with ThreadPoolExecutor(max_workers=2) as executor:
        claimed = list(executor.map(lambda worker: queue.claim(worker, 2), ["worker1", "worker2"]))
    assert len({row["task_id"] for row in claimed}) == 2
    assert queue.claim("worker3", 4) is None
    assert queue.get("bob", "chat", 1, first["task_id"]) is None
    assert queue.get("alice", "chat", 2, first["task_id"]) is None
    for row in claimed:
        queue.finish(row["task_id"], row["worker_id"], "completed", "完成结果")
        finished = queue.get("alice", "chat", 1, row["task_id"])
        assert finished["status"] == "completed"
        assert finished["result"] == "完成结果"


def test_lease_expiry_and_context_reset(queue_database):
    queue, pool = queue_database
    expired = queue.enqueue(SCOPE, "general-purpose", "进程中断")
    queue.claim("old_worker", 4)
    with pool.connection() as conn:
        conn.execute("UPDATE agent_subtasks SET lease_until=now()-interval '1 second' WHERE task_id=%s", (expired["task_id"],))
        conn.commit()
    assert queue.claim("new_worker", 4) is None
    assert queue.get("alice", "chat", 1, expired["task_id"])["status"] == "failed"
    active = queue.enqueue(SCOPE, "general-purpose", "旧上下文运行中")
    queue.claim("worker", 4)
    queued = queue.enqueue(SCOPE, "general-purpose", "旧上下文排队中")
    with pool.connection() as conn:
        conn.execute("UPDATE agent_threads SET context_version=2 WHERE user_id='alice'")
        conn.commit()
    assert queue.heartbeat("worker", [active["task_id"]])[0]["status"] == "cancelling"
    assert queue.claim("worker", 4) is None
    assert queue.get("alice", "chat", 1, queued["task_id"])["status"] == "cancelled"
    # Context invalidation must win a race with successful completion.
    queue.finish(active["task_id"], "worker", "completed", "迟到结果")
    finished = queue.get("alice", "chat", 1, active["task_id"])
    assert finished["status"] == "cancelled"
    assert finished["result"] == finished["error"] == ""
    with pytest.raises(ValueError, match="重置"):
        queue.enqueue(SCOPE, "general-purpose", "过期会话分派")


def test_sandbox_tasks_are_pinned_and_files_survive_completion(queue_database):
    queue, pool = queue_database
    scope = {**SCOPE, "run_id": "parent", "sandbox_worker_id": "owner"}
    with pool.connection() as conn:
        conn.execute("INSERT INTO agent_session_runs VALUES ('alice','chat','parent')")
    task = queue.enqueue(scope, "researcher", "研究材料")
    assert queue.claim("other-worker", 4) is None
    row = queue.claim("owner", 4)
    assert row["task_id"] == task["task_id"]
    access = {**scope, "task_id": row["task_id"], "worker_id": "owner"}
    queue.check_workspace_access(access)
    for changed in ({"worker_id": "other"}, {"user_id": "bob"}, {"run_id": "other"}, {"context_version": 2}):
        with pytest.raises(PermissionError):
            queue.check_workspace_access({**access, **changed})
    with pool.connection() as conn:
        conn.execute("UPDATE agent_threads SET context_version=2 WHERE user_id='alice'")
    with pytest.raises(PermissionError):
        queue.check_workspace_access(access)
    with pool.connection() as conn:
        conn.execute("UPDATE agent_threads SET context_version=1 WHERE user_id='alice'")
    files = [{"path": f'/workspace/subtasks/{row["task_id"]}/report.md', "size_bytes": 12}]
    queue.finish(row["task_id"], "owner", "completed", "摘要", files=files)
    assert queue.get("alice", "chat", 1, row["task_id"])["files"] == files
    with pytest.raises(PermissionError):
        queue.check_workspace_access(access)


def test_pending_sandbox_task_expires_with_owner_and_parent_shutdown_cancels(queue_database):
    queue, pool = queue_database
    scope = {**SCOPE, "run_id": "parent", "sandbox_worker_id": "owner"}
    with pool.connection() as conn:
        conn.execute("INSERT INTO agent_session_runs VALUES ('alice','chat','parent')")
    expired = queue.enqueue(scope, "general-purpose", "进程中断")
    with pool.connection() as conn:
        conn.execute("UPDATE agent_subtasks SET lease_until=now()-interval '1 second' WHERE task_id=%s", (expired["task_id"],))
    queue.heartbeat("owner", [])
    assert queue.claim("owner", 4) is None
    assert queue.get("alice", "chat", 1, expired["task_id"])["status"] == "failed"
    active = queue.enqueue(scope, "general-purpose", "运行中")
    queue.claim("owner", 4)
    pending = queue.enqueue(scope, "researcher", "排队中")
    queue.stop_sandbox_parent("parent", "owner")
    assert queue.get("alice", "chat", 1, active["task_id"])["status"] == "cancelling"
    assert queue.get("alice", "chat", 1, pending["task_id"])["status"] == "cancelled"
    queue.finish_sandbox_parent("parent", "other")
    assert queue.get("alice", "chat", 1, active["task_id"])["status"] == "cancelling"
    queue.finish_sandbox_parent("parent", "owner")
    assert queue.get("alice", "chat", 1, active["task_id"])["status"] == "cancelled"
    queue.finish(active["task_id"], "owner", "completed", "迟到", files=[{"path": "late"}])
    assert queue.get("alice", "chat", 1, active["task_id"])["files"] == []


def test_monitor_is_scoped_and_terminal_snapshot_wins(queue_database):
    from app.subagent_store import public_task

    queue, _ = queue_database
    row = queue.enqueue(SCOPE, "general-purpose", "写作任务")
    task_id = row["task_id"]
    queue.claim("worker", 4)
    queue.save_monitor(task_id, "other", {"phase": "tools"})
    assert not queue.get("alice", "chat", 1, task_id)["monitor"]
    queue.save_monitor(task_id, "worker", {"phase": "waiting"})
    task = public_task(queue.list("alice", "chat", 1)[0])
    assert task["monitor"]["lease_valid"] and task["monitor"]["phase"] == "waiting"
    assert "worker_id" not in task and "lease_until" not in task
    queue.finish(task_id, "worker", "failed", error="子任务执行超时", monitor={"phase": "streaming", "chunks": 42})
    queue.save_monitor(task_id, "worker", {"phase": "waiting"})
    assert queue.get("alice", "chat", 1, task_id)["monitor"] == {"phase": "streaming", "chunks": 42}


def test_user_concurrency_across_threads_and_workers(queue_database):
    queue, pool = queue_database
    with pool.connection() as conn:
        conn.execute("INSERT INTO agent_threads VALUES ('alice', 'other', 1)")
    queue.enqueue(SCOPE, "general-purpose", "first")
    for i in range(33):
        queue.enqueue({**SCOPE, "thread_id": "other"}, "general-purpose", str(i))
    queue.enqueue({**SCOPE, "user_id": "bob"}, "general-purpose", "independent")
    with ThreadPoolExecutor(max_workers=4) as executor:
        rows = list(executor.map(lambda i: queue.claim(f"worker{i}", 1), range(4)))
    assert sorted(row["user_id"] for row in rows if row) == ["alice", "bob"]
    alice = next(row for row in rows if row and row["user_id"] == "alice")
    assert alice["thread_id"] == "chat"
    with pool.connection() as conn:
        conn.execute("UPDATE agent_subtasks SET status='cancelling' WHERE task_id=%s", (alice["task_id"],))
    assert queue.claim("next", 1) is None
    queue.finish(alice["task_id"], alice["worker_id"], "cancelled")
    assert queue.claim("next", 1)["thread_id"] == "other"


@pytest.mark.parametrize("status,terminal", [("running", "failed"), ("cancelling", "cancelled")])
def test_orphan_lease_releases_capacity(queue_database, status, terminal):
    queue, pool = queue_database
    orphan = queue.enqueue(SCOPE, "general-purpose", "结束状态写入失败")["task_id"]
    queue.claim("worker", 2)
    live = queue.enqueue(SCOPE, "general-purpose", "正常运行")["task_id"]
    queue.claim("worker", 2)
    waiting = queue.enqueue(SCOPE, "general-purpose", "等待额度")["task_id"]
    assert queue.claim("worker", 2) is None
    with pool.connection() as conn:
        conn.execute("UPDATE agent_subtasks SET status=%s, lease_until=now()-interval '1 second' WHERE task_id=%s",
                     (status, orphan))
    assert queue.heartbeat("worker", [live]) == [{"task_id": live, "status": "running"}]
    assert queue.claim("worker", 2)["task_id"] == waiting
    assert queue.get("alice", "chat", 1, orphan)["status"] == terminal
