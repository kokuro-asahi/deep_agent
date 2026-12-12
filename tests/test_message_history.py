from contextlib import contextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.business_store import business_store
from app.main import create_app
from app.run_events import run_event_store
from app.schemas import ConversationMessage, CurrentUser
from app.services import runtime


@pytest.mark.parametrize("prefix", ["/v1", "/_ui/v1"])
def test_history_returns_ordered_tools_without_changing_qa_pagination(monkeypatch, prefix):
    created_at = datetime(2026, 12, 9, tzinfo=timezone.utc)
    traces = [
        {"role": "tool_call", "content": [{"type": "tool_call", "tool_call_id": "search-1",
            "tool_name": "bocha_search", "arguments": {"query": "测试"}}]},
        {"role": "tool_callback", "content": [{"type": "tool_callback", "tool_call_id": "search-1",
            "tool_name": "bocha_search", "status": "success", "result": {"type": "json", "content": {"results": []}}}]},
        {"role": "tool_call", "content": [{"type": "tool_call", "tool_call_id": "read-1",
            "tool_name": "read_file", "arguments": {"file_path": "/missing"}}]},
        {"role": "tool_callback", "content": [{"type": "tool_callback", "tool_call_id": "read-1",
            "tool_name": "read_file", "status": "error", "error": {"type": "text", "content": "文件不存在"}}]},
    ]
    rows = [{"role": "user", "content": [{"type": "text", "text": "问题"}]}, *traces,
            {"role": "assistant", "content": [{"type": "text", "text": "回答"}]}]
    rows = [{**row, "run_id": "run-2", "sequence": 2, "created_at": created_at} for row in rows]
    queries = []

    def execute(query, params):
        queries.append((query, params))
        assert params[:2] == ("alice", "chat")
        if "count(DISTINCT sequence)" in query:
            return SimpleNamespace(fetchone=lambda: {"total": 3})
        if "GROUP BY sequence" in query:
            assert params[2:] == (1, 1)  # Page 2 still selects one Q&A round.
            return SimpleNamespace(fetchall=lambda: [{"sequence": 2}])
        assert "'tool_call'" in query and "'tool_callback'" in query
        assert "ORDER BY sequence DESC, message_order ASC, id ASC" in query
        assert params[2] == [2]
        return SimpleNamespace(fetchall=lambda: rows)

    @contextmanager
    def connection():
        yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(business_store, "connection", connection)
    monkeypatch.setattr(business_store, "get_thread", lambda *args: {"context_version": 1})
    monkeypatch.setattr(business_store, "start_api_request_log", lambda **kwargs: None)
    monkeypatch.setattr(runtime, "get_todos", lambda *args: [])
    monkeypatch.setattr(run_event_store, "latest_run", lambda *args: {"run_id": "run-2", "status": "completed"})
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="alice", username="alice", access_level=1, is_admin=False)
    client = TestClient(app)  # Avoid starting production services through lifespan.
    try:
        response = client.get(f"{prefix}/threads/chat/messages", params={"user_id": "alice", "page": 2, "page_size": 1})
    finally:
        client.close()
    assert response.status_code == 200, response.text
    data = response.json()
    assert (data["total_messages"], data["total_pages"], data["has_more"]) == (3, 3, True)
    assert len(data["messages"]) == 1
    conversation = data["messages"][0]
    assert conversation["sequence"] == 2
    assert conversation["user"]["content"][0]["text"] == "问题"
    assert conversation["assistant"]["content"][0]["text"] == "回答"
    assert conversation["tool_messages"] == [
        {**trace, "created_at": "2026-12-09T00:00:00Z"} for trace in traces
    ]
    assert len(queries) == 3


def test_history_without_tools_is_backwards_compatible():
    conversation = ConversationMessage(message_id="conversation_001", run_id="run-1", sequence=1)
    assert conversation.model_dump()["tool_messages"] == []

