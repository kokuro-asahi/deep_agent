"""Opt-in HTTP/disconnect and SQL checks in a disposable PostgreSQL schema."""

import asyncio
import socket
import threading
import time
from uuid import uuid4

import httpx
import psycopg
import pytest
import uvicorn
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.background_runs import background_runs
from app.business_store import BusinessStore, business_store
from app.config import get_settings
from app.main import create_app
from app.run_events import RunEventStore, run_event_store
from app.run_guard import RunGuard


@pytest.fixture
def run_database(request, monkeypatch):
    if not request.config.getoption("--run-postgres"):
        pytest.skip("Use --run-postgres for isolated background run integration tests")
    store = BusinessStore(get_settings())
    uri = store.database_uri()
    schema = f"run_test_{uuid4().hex}"
    with psycopg.connect(uri, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            with ConnectionPool(uri, min_size=1, max_size=8, kwargs={"row_factory": dict_row,
                    "options": f"-csearch_path={schema}", "connect_timeout": 5}) as pool:
                store.pool = pool
                store.setup()
                store.setup()
                monkeypatch.setattr(business_store, "pool", pool)
                def connect():
                    return psycopg.connect(uri, autocommit=True, row_factory=dict_row,
                                           options=f"-csearch_path={schema}", connect_timeout=5)
                monkeypatch.setattr("app.run_guard.RunGuard", lambda business, user, thread:
                                    RunGuard(business, user, thread, connect=connect))
                yield store, connect
        finally:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_event_sql_is_owned_ordered_and_restart_does_not_stop_live_runs(run_database):
    store, connect = run_database
    thread = store.get_or_create_thread("admin", None, "general_assistant", None, [])
    guard = RunGuard(store, "admin", thread["thread_id"], connect=connect)
    guard.open()
    try:
        store.create_run(guard.run_id, "admin", thread["thread_id"], {})
        events = [(1, "run.started", {"run_id": guard.run_id}), (2, "message.delta", {"text": "持久进度"})]
        run_event_store.append(guard.run_id, events)
        run_event_store.append(guard.run_id, events)  # A cancelled flush may already have committed.
        reader = RunEventStore()  # Another API process only needs the database.
        assert [row["sequence"] for row in reader.read("admin", guard.run_id, 1)] == [2]
        assert reader.read("other", guard.run_id, 0) == []
        assert reader.get_run("other", guard.run_id) is None
        store.record_browser_timing(None, guard.run_id, "other", "browser.first_text_rendered", 1)
        store.record_browser_timing(None, guard.run_id, "admin", "browser.first_text_rendered", 210)
        store.record_browser_timing(None, guard.run_id, "admin", "browser.first_text_rendered", 220)
        store.record_browser_timing(None, guard.run_id, "admin", "browser.terminal_received", 80)
        store.record_run_timings(None, guard.run_id, "admin", thread["thread_id"], [
            ("model", "model.call", "completed", 100, {"model_call_id": "model-id"}, {"first_chunk_ms": 50}),
        ])
        with store.connection() as conn:
            rows = conn.execute("""
                SELECT event_name, duration_ms FROM agent_event_logs WHERE run_id = %s ORDER BY id
            """, (guard.run_id,)).fetchall()
        assert rows == [
            {"event_name": "browser.first_text_rendered", "duration_ms": 210},
            {"event_name": "model.call", "duration_ms": 100},
        ]
        reader.recover_interrupted()
        assert reader.get_run("admin", guard.run_id)["status"] == "running"
    finally:
        guard.close(False)  # Simulate process loss: leave the unfinished durable row.
    run_event_store.recover_interrupted()
    assert run_event_store.get_run("admin", guard.run_id)["status"] == "failed"
    store.record_browser_timing(None, guard.run_id, "admin", "browser.terminal_received", 310)
    with store.connection() as conn:
        row = conn.execute("""
            SELECT duration_ms, status FROM agent_event_logs
            WHERE run_id = %s AND event_name = 'browser.terminal_received'
        """, (guard.run_id,)).fetchone()
    assert row == {"duration_ms": 310, "status": "failed"}


def test_real_http_disconnect_then_reconnect_completes_without_resubmission(run_database, monkeypatch):
    store, _ = run_database
    entered, release = threading.Event(), threading.Event()
    calls = []

    async def stream(self, *args):
        calls.append(True)
        yield {"type": "text", "text": "开始执行。"}
        entered.set()
        await asyncio.to_thread(release.wait, 10)
        yield {"type": "text", "text": "后台执行完成。"}

    async def allow(*args):
        return {"blocked": False, "action": "allow"}

    monkeypatch.setattr("app.agent.AgentClient.astream_events", stream)
    monkeypatch.setattr("app.services.runtime.get_sandbox_manager", lambda: None)
    monkeypatch.setattr("app.services.runtime.get_todos", lambda *args: [])
    monkeypatch.setattr("app.model_guard.ModelDisclosureGuard.check", allow)
    store.create_account(dict(username="run-check", password="test-password", access_level=1, is_admin=False, is_active=True))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(create_app(), lifespan="off", log_level="error"))
    server_thread = threading.Thread(target=lambda: server.run(sockets=[sock]), daemon=True)
    server_thread.start()
    try:
        deadline = time.monotonic() + 5
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        with httpx.Client(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}", timeout=10) as client:
            assert client.post("/_ui/v1/auth/login", json={"username": "run-check", "password": "test-password"}).status_code == 200
            response = client.post("/_ui/v1/runs", json={"agent_role": "general_assistant", "content": [{"type": "text", "text": "验证断连"}]})
            assert response.status_code == 202
            run_id, thread_id = response.json()["run_id"], response.json()["thread_id"]
            assert entered.wait(5), client.get(f"/_ui/v1/runs/{run_id}").json()
            history = client.get(f"/_ui/v1/threads/{thread_id}/messages").json()
            assert history["active_run_id"] == run_id
            with client.stream("GET", f"/_ui/v1/runs/{run_id}/events") as response:
                for line in response.iter_lines():
                    if line == "event: run.started":
                        break
            # The TCP/SSE subscriber has left. Execution and its RunGuard survive.
            assert client.get(f"/_ui/v1/runs/{run_id}").json()["status"] == "running"
            assert client.post("/_ui/v1/runs", json={"thread_id": thread_id, "content": [{"type": "text", "text": "重复"}]}).status_code == 409
            release.set()
            restored = client.get(f"/_ui/v1/runs/{run_id}/events?after=1")
            assert restored.status_code == 200
            assert "run.completed" in restored.text or "run.snapshot" in restored.text
            assert "run.started" not in restored.text
            result = client.get(f"/_ui/v1/runs/{run_id}").json()
            assert result["status"] == "completed"
            assert result["message"] == "开始执行。后台执行完成。"
            assert calls == [True]
            history = client.get(f"/_ui/v1/threads/{thread_id}/messages").json()
            assert history["active_run_id"] is None
            assert history["messages"][0]["assistant"]["content"][0]["text"] == result["message"]
    finally:
        release.set()
        deadline = time.monotonic() + 5
        while background_runs.tasks and time.monotonic() < deadline:
            time.sleep(0.01)
        server.should_exit = True
        server_thread.join(10)
        sock.close()
        assert not server_thread.is_alive()


def test_cancel_is_owned_idempotent_and_serializes_delegation_and_completion(run_database):
    from app.subagent_store import subagent_store
    store, _ = run_database
    thread = store.get_or_create_thread("admin", None, "general_assistant", None, [])
    store.create_run("parent", "admin", thread["thread_id"], {})
    store.create_run("other", "admin", thread["thread_id"], {})
    scope = {"user_id": "admin", "thread_id": thread["thread_id"], "context_version": 1, "run_id": "parent"}
    first = subagent_store.enqueue(scope, "general-purpose", "执行中的任务")
    subagent_store.claim("worker", 4)
    second = subagent_store.enqueue(scope, "general-purpose", "排队中的任务")
    untouched = subagent_store.enqueue({**scope, "run_id": "other"}, "general-purpose", "其他轮次")
    reader = RunEventStore()  # Simulate a request handled by another process.
    assert reader.request_cancel("stranger", "parent") is None
    assert reader.get_run("admin", "parent")["status"] == "running"
    for _ in range(2):
        assert reader.request_cancel("admin", "parent")["status"] == "cancelling"
    with store.connection() as conn:
        rows = {row["task_id"]: row["status"] for row in conn.execute("SELECT task_id,status FROM agent_subtasks").fetchall()}
    assert rows == {first["task_id"]: "cancelling", second["task_id"]: "cancelled", untouched["task_id"]: "pending"}
    with pytest.raises(ValueError, match="停止"):
        subagent_store.enqueue(scope, "general-purpose", "不允许再派发")
    assert store.complete_run("parent", "迟到的完成") is False
    store.fail_run("parent", "ERROR", "迟到的失败", False)
    assert reader.get_run("admin", "parent")["status"] == "cancelling"
    subagent_store.finish(first["task_id"], "worker", "completed", "迟到的结果")
    assert not subagent_store.cancelling_parent_tasks("parent")
    assert reader.finish_cancel("admin", "parent")["status"] == "cancelled"
    assert reader.request_cancel("admin", "parent")["status"] == "cancelled"
    assert store.complete_run("other", "已完成") is True
    assert reader.request_cancel("admin", "other")["status"] == "completed"


@pytest.mark.parametrize("race", ["waiting", "failure"])
def test_whole_round_cancel_saves_partial_history_drains_children_and_releases_lock(run_database, monkeypatch, race):
    from types import SimpleNamespace
    from app.background_runs import BackgroundRuns, subscribe_run
    from app.schemas import RunRequest
    from app.services import RunService
    from app.subagents import SubagentWorker
    from app.subagent_store import subagent_store
    from app.observability import run_id_var

    store, connect = run_database
    if race == "failure":
        monkeypatch.setattr("app.background_runs.POLL_SECONDS", 10)
    parent_entered, child_entered = asyncio.Event(), asyncio.Event()
    child_exited = []
    thread = store.get_or_create_thread("admin", None, "general_assistant", None, [])

    class ChildGraph:
        async def astream(self, *args, **kwargs):
            child_entered.set()
            try:
                await asyncio.Event().wait()
                yield "updates", {}
            finally:
                child_exited.append(True)

    settings = SimpleNamespace(subagents_enabled=True, agent_backend="deepagents", subagent_concurrency=1,
                               subagent_timeout_seconds=60, subagent_max_tool_calls=10, max_tool_calls=10)
    worker = SubagentWorker(settings, subagent_store,
                            SimpleNamespace(get_subagent=lambda *args, **kwargs: ChildGraph()))
    monkeypatch.setattr("app.subagents.subagent_worker", worker)

    async def stream(self, *args):
        scope = {"user_id": "admin", "thread_id": thread["thread_id"], "context_version": 1, "run_id": run_id_var.get()}
        for description in ("执行中的子任务", "排队中的子任务"):
            await asyncio.to_thread(subagent_store.enqueue, scope, "general-purpose", description)
        yield {"type": "text", "text": "保留这段部分回复"}
        yield {"type": "trace", "message": {"role": "tool_call", "content": [
            {"tool_call_id": "unfinished", "tool_name": "task", "arguments": {"description": "执行中的子任务"}}]}}
        parent_entered.set()
        if race == "failure":
            await child_entered.wait()
            await asyncio.to_thread(RunEventStore().request_cancel, "admin", scope["run_id"])
            raise RuntimeError("停止与工具异常同时发生")
        await asyncio.Event().wait()

    async def allow(*args): return {"blocked": False, "action": "allow"}
    monkeypatch.setattr("app.agent.AgentClient.astream_events", stream)
    monkeypatch.setattr("app.services.runtime.get_sandbox_manager", lambda: None)
    monkeypatch.setattr("app.services.runtime.get_todos", lambda *args: [])
    monkeypatch.setattr("app.model_guard.ModelDisclosureGuard.check", allow)

    async def run():
        manager, service = BackgroundRuns(), RunService()
        worker.start()
        try:
            request = RunRequest(user_id="admin", thread_id=thread["thread_id"], content=[{"type": "text", "text": "整体停止"}])
            accepted = await manager.submit(service, request)
            owner = manager.tasks[accepted["run_id"]]
            await asyncio.wait_for(parent_entered.wait(), 3)
            await asyncio.wait_for(child_entered.wait(), 3)
            await asyncio.to_thread(RunEventStore().request_cancel, "admin", accepted["run_id"])
            await asyncio.wait_for(owner, 5)
            result = await asyncio.to_thread(run_event_store.get_run, "admin", accepted["run_id"])
            assert result["status"] == "cancelled" and result["message"] == "保留这段部分回复"
            assert child_exited and service._run_guard.closed
            tasks = await asyncio.to_thread(subagent_store.list, "admin", thread["thread_id"], 1)
            assert len(tasks) == 2 and {task["status"] for task in tasks} == {"cancelled"}
            history = await service.messages("admin", thread["thread_id"], 1, 100)
            assert history.run_status == "cancelled" and history.active_run_id is None
            assert history.messages[0].assistant.content[0]["text"] == "保留这段部分回复"
            assert history.messages[0].tool_messages[0].role == "tool_call"
            output = "".join([item async for item in subscribe_run("admin", accepted["run_id"])])
            assert "run.cancelled" in output and "run.failed" not in output
            next_guard = RunGuard(store, "admin", thread["thread_id"], connect=connect)
            await asyncio.to_thread(next_guard.open)
            await asyncio.to_thread(next_guard.close)
        finally:
            await manager.stop()
            await worker.stop()

    asyncio.run(run())


def test_synchronous_json_run_can_be_cancelled_from_another_request(run_database, monkeypatch):
    from app.schemas import RunRequest
    from app.services import RunService
    store, _ = run_database
    thread = store.get_or_create_thread("admin", None, "general_assistant", None, [])
    entered = asyncio.Event()
    async def invoke(*args):
        entered.set()
        await asyncio.Event().wait()
    async def allow(*args): return {"blocked": False, "action": "allow"}
    monkeypatch.setattr("app.agent.AgentClient.ainvoke", invoke)
    monkeypatch.setattr("app.services.runtime.get_sandbox_manager", lambda: None)
    monkeypatch.setattr("app.model_guard.ModelDisclosureGuard.check", allow)

    async def run():
        service = RunService()
        task = asyncio.create_task(service.run_json(RunRequest(user_id="admin", thread_id=thread["thread_id"],
            stream=False, content=[{"type": "text", "text": "同步执行"}])))
        await asyncio.wait_for(entered.wait(), 3)
        await asyncio.to_thread(RunEventStore().request_cancel, "admin", service._run_guard.run_id)
        result = await asyncio.wait_for(task, 5)
        assert result.status == "cancelled" and result.error is None
        assert service._run_guard.closed
    asyncio.run(run())


def test_shared_budget_serializes_parallel_agents(run_database):
    from concurrent.futures import ThreadPoolExecutor
    from app.agent_execution_guard import ExecutionGuard

    store, _ = run_database
    store.create_run("shared", "admin", "thread", {})
    config = get_settings().__class__()
    with store.connection() as conn:
        conn.execute("UPDATE agent_runs SET budget_tools=500, budget_tokens=10000000 WHERE run_id='shared'")
    guards = [ExecutionGuard(config, "shared", child=i > 0) for i in range(6)]
    with ThreadPoolExecutor(6) as pool:
        admitted = list(pool.map(lambda guard: guard.admit({"name": "read_file", "args": {}}), guards))
    assert admitted == [None] * 6
    assert all(not guard.closing() for guard in guards)
    guards[0].account(tokens=95)
    guards[1].account(tokens=5)
    latest = ExecutionGuard(config, "shared")
    latest.account()
    assert (latest.total, latest.tokens) == (506, 10000100)
