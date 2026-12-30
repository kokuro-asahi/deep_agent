from base64 import b64encode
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


@pytest.fixture
def history_client(monkeypatch):
    monkeypatch.setattr(business_store, "get_thread", lambda *args: {"context_version": 1})
    monkeypatch.setattr(business_store, "start_api_request_log", lambda **kwargs: None)
    monkeypatch.setattr(runtime, "get_todos", lambda *args: [])
    monkeypatch.setattr(run_event_store, "latest_run", lambda *args: {"run_id": "run-2", "status": "completed"})
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="alice", username="alice", access_level=1, is_admin=False)
    client = TestClient(app)  # Avoid starting production services through lifespan.
    try:
        yield client
    finally:
        client.close()


@pytest.mark.parametrize("prefix", ["/v1", "/_ui/v1"])
def test_history_returns_ordered_tools_without_changing_qa_pagination(monkeypatch, history_client, prefix):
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
        if "agent_run_events" in query:
            assert params[2] == ["run-2"]
            assert "ORDER BY e.run_id, e.sequence" in query
            return SimpleNamespace(fetchall=lambda: [
                {"run_id": "run-2", "event": name, "data": data} for name, data in [
                    ("message.delta", {"text": "正在"}), ("message.delta", {"text": "检索"}),
                    ("tool.call.started", {"tool_type": "bocha_search", "tool_call_id": "search-1"}),
                    ("tool.call.completed", {"result": {"base64": "omitted", "results": []}}),
                    ("message.delta", {"text": "回答"}),
                ]
            ])
        assert "'tool_call'" in query and "'tool_callback'" in query
        assert "ORDER BY sequence DESC, message_order ASC, id ASC" in query
        assert params[2] == [2]
        return SimpleNamespace(fetchall=lambda: rows)

    @contextmanager
    def connection():
        yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(business_store, "connection", connection)
    response = history_client.get(
        f"{prefix}/threads/chat/messages", params={"user_id": "alice", "page": 2, "page_size": 1})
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
    assert len(queries) == 4
    assert conversation["events"] == [
        {"event": "message.delta", "data": {"text": "正在检索"}},
        {"event": "tool.call.started", "data": {"tool_type": "bocha_search", "tool_call_id": "search-1"}},
        {"event": "tool.call.completed", "data": {"result": {"results": []}}},
        {"event": "message.delta", "data": {"text": "回答"}},
    ]


@pytest.mark.parametrize("prefix", ["/v1", "/_ui/v1"])
def test_history_omits_inline_base64_from_stored_messages(monkeypatch, history_client, prefix):
    encoded = b64encode(bytes(800 * 1024)).decode("ascii")
    inline_url = f"data:image/png;BASE64,{encoded}"
    attachment_url = "/v1/threads/chat/files/content?user_id=alice&path=/workspace/uploads/input.png"
    generated_url = "https://example.com/generated.png?signature=example"
    image_path = "/workspace/generated.png"
    read_result = {"type": "image", "mime_type": "image/png", "base64": encoded}
    user_images = [
        {"type": "image", "url": inline_url, "file_name": "inline.png"},
        {"type": "image", "url": attachment_url},
    ]
    row = {
        "message_id": "conversation_002", "run_id": "run-2", "sequence": 2,
        "user": {"content": user_images},
        "assistant": {"content": [
            {"type": "text", "text": f"预览 <{inline_url}> 完成"},
            {"type": "image", "metadata": {"url": generated_url}},
        ]},
        "tool_messages": [
            {"role": "tool_call", "content": [{
                "type": "tool_call", "tool_name": "read_file", "tool_call_id": "read-1",
                "arguments": {"file_path": image_path},
            }]},
            {"role": "tool_callback", "content": [{
                "type": "tool_callback", "tool_name": "read_file", "tool_call_id": "read-1", "status": "success",
                "result": {"type": "json", "content": [read_result]},
            }]},
        ],
    }
    monkeypatch.setattr(business_store, "paged_conversations", lambda *args: ([row], 1))

    response = history_client.get(f"{prefix}/threads/chat/messages", params={"user_id": "alice"})

    assert response.status_code == 200
    assert len(encoded) > 1_000_000
    assert len(response.content) < 4096
    conversation = response.json()["messages"][0]
    assert conversation["user"]["content"] == [
        {"type": "image", "file_name": "inline.png"},
        {"type": "image", "url": attachment_url},
    ]
    assert conversation["assistant"]["content"] == [
        {"type": "text", "text": "预览 <[内联数据已省略]> 完成"},
        {"type": "image", "metadata": {"url": generated_url}},
    ]
    call, callback = [message["content"][0] for message in conversation["tool_messages"]]
    assert call["arguments"]["file_path"] == image_path
    assert callback["result"]["content"] == [{"type": "image", "mime_type": "image/png"}]
    assert read_result["base64"] == encoded
    assert user_images[0]["url"] == inline_url


def test_history_without_tools_is_backwards_compatible():
    conversation = ConversationMessage(message_id="conversation_001", run_id="run-1", sequence=1)
    assert conversation.model_dump()["tool_messages"] == []



def test_active_history_leaves_concurrent_completion_for_sse(monkeypatch, history_client):
    monkeypatch.setattr(run_event_store, "latest_run", lambda *args: {"run_id": "r1", "status": "running"})
    monkeypatch.setattr(business_store, "paged_conversations", lambda *args: ([], 0))
    prefix = [{"sequence": 1, "event": "message.delta", "data": {"text": "前文"}}]

    def read(user, run, after, limit):
        assert (user, run, after) == ("alice", "r1", 0)
        return prefix + [{"sequence": 2, "event": "run.completed", "data": {}}]

    monkeypatch.setattr(run_event_store, "read", read)
    response = history_client.get("/_ui/v1/threads/chat/messages", params={"user_id": "alice"})
    assert response.status_code == 200
    assert response.json()["active_run_events"] == prefix
