import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager, nullcontext
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from scripts.run_inspector import server


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "LOCAL_ENV", tmp_path / ".env")
    monkeypatch.setattr(server, "ROOT_ENV", tmp_path / "project.env")
    server.ROOT_ENV.write_text(
        "PG_HOST=127.0.0.1\nPG_DATABASE=old\nPG_USER=reader\nPG_PASSWORD=original-secret\n"
    )
    return TestClient(
        server.app, base_url="http://127.0.0.1:8096", headers={"x-inspector": "1"}
    )


def test_config_private_and_local_only(client):
    response = client.get("/api/config")
    assert response.status_code == 200
    assert "original-secret" not in response.text and "password" not in response.text
    assert response.headers["cache-control"] == "no-store"
    assert (
        client.get(
            "/api/config", headers={"origin": "https://outside.invalid"}
        ).status_code
        == 403
    )
    assert (
        client.get("/api/config", headers={"host": "outside.invalid"}).status_code
        == 403
    )
    assert client.get("/api/config", headers={"x-inspector": "0"}).status_code == 403
    assert client.get("/static/.env").status_code == 404
    res = client.post("/api/runs", json={"db": {"password": "do-not-echo", "port": -1}})
    assert res.status_code == 422 and "do-not-echo" not in res.text


def test_remote_access_requires_login_and_same_origin(client, monkeypatch):
    monkeypatch.setattr(
        server.app, "state", SimpleNamespace(remote_password="test-password")
    )
    client.base_url = "http://192.0.2.14:8096"
    credentials = ("inspector", "test-password")
    for path in ("/", "/static/app.js", "/api/config", "http://localhost:8096/"):
        response = client.get(path)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Basic ")
        assert client.get(path, auth=("inspector", "wrong")).status_code == 401
        assert client.get(path, auth=credentials).status_code == 200
    for headers in (
        {"origin": "http://192.0.2.15:8096"},
        {"host": "outside.invalid"},
        {"x-inspector": "0"},
    ):
        assert (
            client.get("/api/config", auth=credentials, headers=headers).status_code
            == 403
        )
    response = client.get(
        "/api/config", auth=credentials, headers={"origin": "http://192.0.2.14:8096"}
    )
    assert response.status_code == 200
    assert "test-password" not in response.text


def test_remote_start_requires_password():
    result = subprocess.run(
        [sys.executable, ".", "--host", "0.0.0.0", "--port", "0"],
        check=False,
        cwd=server.HERE,
        env={**os.environ, "INSPECTOR_PASSWORD": ""},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2
    assert "INSPECTOR_PASSWORD" in result.stderr


@pytest.mark.parametrize(
    "status,realm,ready",
    [
        (200, None, False),
        (200, "Inspector", False),
        (401, "Other", False),
        (401, "Inspector", True),
    ],
)
def test_start_script_checks_loopback_listener(tmp_path, status, realm, ready):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            if realm:
                self.send_header(
                    "WWW-Authenticate", f'Basic realm="{realm}", charset="UTF-8"'
                )
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Handler) as listener:
        port = str(listener.server_port)
        thread = Thread(target=listener.serve_forever, args=(0.05,))
        thread.start()
        try:
            result = subprocess.run(
                ["bash", "start.sh"],
                cwd=server.HERE,
                env={
                    **os.environ,
                    "HOME": str(tmp_path),
                    "INSPECTOR_PORT": port,
                    "INSPECTOR_PASSWORD": "",
                    "VIRTUAL_ENV": sys.prefix,
                },
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=10,
            )
        finally:
            listener.shutdown()
            thread.join()
    if ready:
        assert result.returncode == 0
        assert "无需重复启动" in result.stdout
    else:
        assert result.returncode == 1
        assert f"127.0.0.1:{port}" in result.stderr
        assert "INSPECTOR_PORT" in result.stderr


def test_server_managed_environments(client, monkeypatch):
    assert server.environment().database == "old"
    server.LOCAL_ENV.write_text("PG_DATABASE=local\nPG_USER=local-reader\n")
    for env in ("dev", "test"):
        server.LOCAL_ENV.with_name(".env." + env).write_text(
            f"PG_DATABASE={env}\nPG_USER={env}-reader\n"
        )
    monkeypatch.setenv("PG_PASSWORD", "private")
    assert client.get("/api/config").json() == {"available": ["default", "dev", "test"]}
    assert server.environment().database == "local"
    assert server.environment("test").password.get_secret_value() == ""
    assert client.post("/api/runs", json={"env": "prod"}).status_code == 422
    assert client.post("/api/runs", json={"env": "../.env"}).status_code == 422
    assert client.post("/api/runs", json={"save": True}).status_code == 422
    seen = []

    @contextmanager
    def fake_connection(db):
        seen.append(db.database)
        yield None

    monkeypatch.setattr(server, "connection", fake_connection)
    monkeypatch.setattr(server, "recent", lambda conn, q: {"runs": [], "more": False})
    for env in ("test", "dev", "default"):
        assert client.post("/api/runs", json={"env": env}).status_code == 200
    assert seen == ["test", "dev", "local"]
    for endpoint, params in [
        ("runs", {}),
        ("stats", {"start": "2026-12-01", "end": "2026-12-31"}),
        ("inspect", {"run_id": "a"}),
        ("events", {"run_id": "a"}),
        ("call", {"run_id": "a", "call_id": "t"}),
        ("detail", {"run_id": "a", "event_id": 1}),
    ]:
        assert (
            client.post(
                "/api/" + endpoint,
                json={
                    **params,
                    "db": {"host": "localhost", "database": "foo", "user": "x"},
                },
            ).status_code
            == 422
        )


def test_detail_and_tool_history(client, monkeypatch):
    class Conn:
        def transaction(self):
            return nullcontext()

        def execute(self, sql, params):
            assert "run_id=%s" in sql
            self.params = params
            self.sql = sql
            return self

        def fetchone(self):
            if self.params == ("run", 10):
                return {
                    "id": 10,
                    "event_name": "model.call",
                    "output_summary": {"tool_call_ids": ["one"]},
                }
            return None

        def fetchall(self):
            if "FROM agent_messages" in self.sql:
                if self.params == ("run",):
                    return [{"role": "user", "payload": "hello"}]
                assert self.params == ("run", "one")
                return [
                    {"sequence": 1, "payload": "input"},
                    {"sequence": 2, "payload": "output"},
                ]
            return []

    monkeypatch.setattr(server, "connection", lambda db: nullcontext(Conn()))
    result = client.post("/api/detail", json={"run_id": "run", "event_id": 10}).json()
    assert result["record"]["output_summary"]["tool_call_ids"] == ["one"]
    assert result["messages"][0]["payload"] == "hello"
    assert (
        client.post("/api/detail", json={"run_id": "other", "event_id": 10}).status_code
        == 404
    )
    result = client.post("/api/call", json={"run_id": "run", "call_id": "one"}).json()
    assert result["source"] == "agent_messages"
    assert [r["sequence"] for r in result["events"]] == [1, 2]


def test_sql_queries_and_example():
    for key in server.FILES:
        query = server.script(key)
        assert query.replace("%%", "").count("%s") == 1
        assert not re.search("run_[a-f0-9]{32}", query)
    assert "'all'::text AS view_mode" in server.script("timeline")
    assert "NULL::bigint[] AS selected" in server.script("repeat")
    data = json.loads((server.HERE / "static" / "sample.json").read_text())
    assert not data["warnings"]
    assert data["run"]["session_title"] == "短剧大纲评估"
    assert "人物动机" in data["run"]["user_input"]
    assert all(data[k] for k in server.FILES)
    assert len(data["repeat"]) == 3
    assert max(r["连续相同次数"] or 0 for r in data["tools"]) == 3
    assert any(r["重点"] == "重试" for r in data["timeline"])


def test_session_is_readonly(client, monkeypatch):
    statements = []

    class Conn:
        def transaction(self):
            return nullcontext()

        def execute(self, sql, *args):
            statements.append((sql, args))
            return self

        def fetchall(self):
            return []

    @contextmanager
    def connect(**kwargs):
        assert "default_transaction_read_only=on" in kwargs["options"]
        yield Conn()

    monkeypatch.setattr(server.psycopg, "connect", connect)
    assert (
        client.post(
            "/api/runs", json={"search": "example-query", "user_id": " alice "}
        ).status_code
        == 200
    )
    assert "READ ONLY" in statements[0][0]
    assert "user_id=%s" in statements[-1][0]
    assert statements[-1][1][0][2:4] == ("alice", "alice")
    assert "example-query" not in statements[-1][0]
    assert "example-query" in statements[-1][1][0]
    assert (
        client.post("/api/call", json={"run_id": "abc", "call_id": "cid"}).status_code
        == 200
    )
    assert all(s[1][0] == ("abc", "cid") for s in statements[-2:])


def test_stats_validation_and_query(client, monkeypatch):
    params = {"start": "2026-12-01", "end": "2026-12-31", "user_id": " demo "}
    for bad in [{"period": "year"}, {"end": "2026-11-30"}, {"start": "2026-11-31"}]:
        assert client.post("/api/stats", json=params | bad).status_code == 422

    class Conn:
        def execute(self, sql, args):
            assert args[0] == period
            assert args[-2:] == ("demo", "demo")
            assert "demo" not in sql
            return self

        def fetchall(self):
            return [{"period": "2026-12-01", "success": 2, "failed": 1}]

    monkeypatch.setattr(server, "connection", lambda db: nullcontext(Conn()))
    for period in ("day", "week", "month"):
        result = client.post("/api/stats", json=params | {"period": period})
        assert result.json()["rows"] == Conn().fetchall()


def test_prompt_lookup_is_optional(client, monkeypatch):
    class Conn:
        def transaction(self):
            return nullcontext()

        def execute(self, sql, args):
            if "agent_messages" in sql:
                raise server.psycopg.errors.InsufficientPrivilege()
            return self

        def fetchall(self):
            return [{"run_id": "run"}]

    monkeypatch.setattr(server, "connection", lambda db: nullcontext(Conn()))
    result = client.post("/api/runs", json={}).json()
    assert result["runs"] == [{"run_id": "run"}]
    assert "权限" in result["warnings"][0]
