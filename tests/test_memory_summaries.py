from contextlib import contextmanager
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.postgres import PostgresSaver
import pytest

from app.api import threads
from app.auth import get_current_user
from app import memory_summaries
from app.schemas import CurrentUser


@pytest.fixture(params=[False, True], ids=["user", "admin"])
def summaries_api(monkeypatch, request):
    state = SimpleNamespace(user=CurrentUser(user_id="owner", username="owner", access_level=3, is_admin=request.param),
                            calls=[], rows=[])
    monkeypatch.setattr(memory_summaries.business_store, "get_thread", lambda user, thread:
                        {"context_version": 3} if (user, thread) == ("owner", "thread_a") else None)

    def execute(query, params):
        state.calls.append((query, params))
        return SimpleNamespace(fetchall=lambda: state.rows)

    @contextmanager
    def connection():
        yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(memory_summaries.business_store, "connection", connection)
    app = FastAPI()
    app.include_router(threads.router)
    app.dependency_overrides[get_current_user] = lambda: state.user
    state.app = app
    with TestClient(app) as client:
        state.client = client
        yield state


def event_row(checkpoint_id, version=1, summary="测试摘要"):
    event = {"summary_message": HumanMessage(content=summary), "cutoff_index": 8,
             "file_path": "/state/conversation_history/session_test.md"}
    encoding, blob = PostgresSaver(None).serde.dumps_typed(event)
    return {"context_version": version, "checkpoint_id": checkpoint_id,
            "created_at": "2026-11-20T01:00:00Z", "inline_event": None, "type": encoding, "blob": blob}


def test_reads_summary_blob_with_pagination_and_version_filter(summaries_api):
    state = summaries_api
    state.rows = [event_row("00000000-0000-0000-0000-000000000003", 2),
                  event_row("00000000-0000-0000-0000-000000000002", 2)]
    response = state.client.get("/v1/threads/thread_a/summaries?context_version=2&limit=1")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["current_context_version"] == 3
    assert body["next_cursor"] == state.rows[0]["checkpoint_id"]
    assert len(body["summaries"]) == 1
    assert body["summaries"][0]["summary"] == "测试摘要"
    assert body["summaries"][0]["cutoff_index"] == 8
    assert state.calls[0][1] == (3, "owner:thread_a:v", 2, 2, None, None, 2)
    assert "messages" not in state.calls[0][0]
    state.rows = state.rows[1:]
    response = state.client.get("/v1/threads/thread_a/summaries", params={
        "context_version": 2, "limit": 1, "cursor": body["next_cursor"]})
    assert response.json()["next_cursor"] is None
    assert state.calls[-1][1][-3:-1] == (body["next_cursor"], body["next_cursor"])


@pytest.mark.parametrize("access_level", [1, 2, 3])
def test_non_admin_can_read_own_summaries_at_any_access_level(summaries_api, access_level):
    state = summaries_api
    state.user = state.user.model_copy(update={"is_admin": False, "access_level": access_level})
    state.rows = [event_row("00000000-0000-0000-0000-000000000001")]
    response = state.client.get("/v1/threads/thread_a/summaries")
    assert response.status_code == 200
    assert response.json()["summaries"][0]["summary"] == "测试摘要"
    assert state.calls[0][1][1] == "owner:thread_a:v"


def test_requires_login_and_owns_thread(summaries_api):
    state = summaries_api
    assert state.client.get("/v1/threads/another_users_thread/summaries").status_code == 404
    assert not state.calls
    state.app.dependency_overrides.clear()
    assert state.client.get("/v1/threads/thread_a/summaries").status_code == 401
    assert not state.calls


@pytest.mark.parametrize("params", [{"context_version": 0}, {"context_version": 4},
                                    {"cursor": "invalid"}, {"limit": 101}])
def test_rejects_invalid_queries_before_reading_checkpoints(summaries_api, params):
    assert summaries_api.client.get("/v1/threads/thread_a/summaries", params=params).status_code == 422
    assert not summaries_api.calls


def test_empty_history_and_corrupt_summary_are_explicit(summaries_api):
    state = summaries_api
    assert state.client.get("/v1/threads/thread_a/summaries").json()["summaries"] == []
    broken = event_row("00000000-0000-0000-0000-000000000002")
    broken["blob"] = b"invalid"
    state.rows = [broken, event_row("00000000-0000-0000-0000-000000000001")]
    result = state.client.get("/v1/threads/thread_a/summaries").json()["summaries"]
    assert result[0]["error"]
    assert result[0]["summary"] == ""
    assert result[1]["summary"] == "测试摘要"
