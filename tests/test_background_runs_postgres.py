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
        reader.recover_interrupted()
        assert reader.get_run("admin", guard.run_id)["status"] == "running"
    finally:
        guard.close(False)  # Simulate process loss: leave the unfinished durable row.
    run_event_store.recover_interrupted()
    assert run_event_store.get_run("admin", guard.run_id)["status"] == "failed"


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
