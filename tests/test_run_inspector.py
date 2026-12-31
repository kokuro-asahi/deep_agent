import json
import re
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient

from scripts.run_inspector import server


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "LOCAL_ENV", tmp_path / ".env")
    monkeypatch.setattr(server, "ROOT_ENV", tmp_path / "project.env")
    server.ROOT_ENV.write_text(
        "PG_DATABASE=old\nPG_USER=reader\nPG_PASSWORD=original-secret\n"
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


def test_env_roundtrip_and_opt_in(client, monkeypatch):
    config = {
        "host": "localhost",
        "port": 5432,
        "user": "reader",
        "database": "new",
        "password": "secret'\\$\\n#测试",
        "sslmode": "require",
    }

    @contextmanager
    def fake_connection(db):
        assert db.password.get_secret_value() == config["password"]
        yield None

    monkeypatch.setattr(server, "connection", fake_connection)
    monkeypatch.setattr(server, "recent", lambda conn, q: {"runs": [], "more": False})
    assert client.post("/api/runs", json={"db": config}).status_code == 200
    assert not server.LOCAL_ENV.exists()
    assert (
        client.post("/api/runs", json={"db": config, "save": True}).status_code == 200
    )
    assert server.LOCAL_ENV.stat().st_mode & 0o077 == 0
    assert server.environment().password.get_secret_value() == config["password"]
    assert server.environment().sslmode == "require"
    assert client.get("/api/config").json()["config"]["database"] == "new"
    assert "original-secret" in server.ROOT_ENV.read_text()


def test_sql_queries_and_example():
    for key in server.FILES:
        query = server.script(key)
        assert query.replace("%%", "").count("%s") == 1
        assert not re.search("run_[a-f0-9]{32}", query)
    assert "'all'::text AS view_mode" in server.script("timeline")
    assert "NULL::bigint[] AS selected" in server.script("repeat")
    data = json.loads((server.HERE / "static" / "sample.json").read_text())
    assert not data["warnings"]
    assert all(data[k] for k in server.FILES)
    assert len(data["repeat"]) == 3
    assert max(r["连续相同次数"] or 0 for r in data["tools"]) == 3
    assert any(r["重点"] == "重试" for r in data["timeline"])


def test_session_is_readonly(client, monkeypatch):
    statements = []

    class Conn:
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
    assert client.post("/api/runs", json={"search": "example-query"}).status_code == 200
    assert "READ ONLY" in statements[0][0]
    assert "example-query" not in statements[-1][0]
    assert "example-query" in statements[-1][1][0]
    assert (
        client.post("/api/call", json={"run_id": "abc", "call_id": "cid"}).status_code
        == 200
    )
    assert all(s[1][0] == ("abc", "cid") for s in statements[-2:])
