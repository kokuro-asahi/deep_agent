"""The integration API has no account/session dependency; the workspace still does."""

from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from app.api import public
from app.api import runs
from app.business_store import business_store
from app.main import create_app
from app.schemas import RunAccepted
from app.services import RunService


@pytest.fixture
def api(monkeypatch):
    state = SimpleNamespace(calls=[], user_id="external-user", thread_id="thread_external")
    monkeypatch.setattr(business_store, "start_api_request_log", lambda **kwargs: None)

    def no_auth(*args, **kwargs):
        pytest.fail("The public API must not query login accounts or sessions")

    monkeypatch.setattr(business_store, "get_session_user", no_auth)
    monkeypatch.setattr(business_store, "get_login_user", no_auth)
    monkeypatch.setattr(business_store, "get_thread", lambda user, thread:
                        {"context_version": 1} if (user, thread) == (state.user_id, state.thread_id) else None)

    async def user_threads(self, user_id, limit):
        state.calls.append(("threads", user_id, limit))
        return {"user_id": user_id, "threads": []}

    async def history(self, user_id, thread_id, page, page_size):
        state.calls.append(("messages", user_id, thread_id))
        return {"user_id": user_id, "thread_id": thread_id, "page": page, "page_size": page_size,
                "total_pages": 0, "total_messages": 0, "has_more": False, "messages": getattr(state, "messages", [])}

    async def json_run(self, request):
        state.calls.append(("run", request.user_id))
        return {"run_id": "run_external", "user_id": request.user_id, "thread_id": state.thread_id,
                "status": "completed", "message": "ok", "artifacts": getattr(state, "artifacts", [])}

    async def accepted(service, request):
        state.calls.append(("background", request.user_id))
        return RunAccepted(run_id="run_external", user_id=request.user_id,
                           thread_id=state.thread_id).model_dump()

    monkeypatch.setattr(RunService, "threads", user_threads)
    monkeypatch.setattr(RunService, "messages", history)
    monkeypatch.setattr(RunService, "run_json", json_run)
    monkeypatch.setattr(runs.background_runs, "submit", accepted)
    monkeypatch.setattr(runs.run_event_store, "get_run", lambda user, run:
                        {"run_id": run, "user_id": user, "status": "completed"}
                        if user == state.user_id and run == "run_external" else None)

    async def subscribe(user, run, after, *, replay):
        assert replay == {}
        state.calls.append(("events", user, run, after))
        yield 'event: run.snapshot\ndata: {"status":"completed"}\n\n'

    monkeypatch.setattr(runs, "subscribe_run", subscribe)
    client = TestClient(create_app())  # Deliberately do not start production services.
    state.client = client
    yield state
    client.close()


def test_public_submission_needs_business_id_and_no_credentials(api):
    body = {"user_id": api.user_id, "agent_role": "general_assistant",
            "content": [{"type": "text", "text": "hello"}]}
    assert api.client.post("/v1/runs", json={**body, "stream": False}).status_code == 200
    response = api.client.post("/v1/runs", json=body)
    assert response.status_code == 202 and response.json()["user_id"] == api.user_id
    assert api.calls == [("run", api.user_id), ("background", api.user_id)]
    body.pop("user_id")
    assert api.client.post("/v1/runs", json=body).status_code == 422
    assert api.client.get("/_ui/v1/skills").status_code == 401


def test_public_queries_ignore_invalid_cookie_and_authorization(api):
    api.client.cookies.set("deepagent_session", "expired")
    params = {"user_id": api.user_id}
    headers = {"Authorization": "Basic invalid", "Origin": "https://external.example"}
    for path in ["/v1/threads/mine", f"/v1/threads/{api.thread_id}/messages", "/v1/runs/run_external"]:
        assert api.client.get(path, params=params, headers=headers).status_code == 200
    assert api.client.get(f"/v1/threads/by-user/{api.user_id}", headers=headers).status_code == 200
    response = api.client.get("/v1/runs/run_external/events", params={**params, "after": 2},
                              headers={**headers, "Last-Event-ID": "5"})
    assert response.status_code == 200 and "run.snapshot" in response.text
    assert api.calls[-1] == ("events", api.user_id, "run_external", 5)
    assert api.client.get("/v1/runs/run_external", params={"user_id": "other"}).status_code == 404
    assert api.client.get("/v1/runs/run_external/events", params={**params, "after": -1}).status_code == 422


def test_public_json_history_and_subtasks_preserve_artifact_links(api, monkeypatch):
    from app.sandbox.delivery import artifact_url

    url = artifact_url(SimpleNamespace(cos_secret_key="test"), vars(api), bucket="bucket",
                       region="region", key="report.pdf", name="报告.pdf", mime_type="application/pdf",
                       size=20, etag="version")
    artifact = {"artifact_id": "report", "type": "file", "metadata": {"url": url, "expires_at": None}}
    api.artifacts = [artifact]
    api.messages = [{"message_id": "msg", "run_id": "run", "sequence": 1, "assistant": {"content": [artifact]}}]
    monkeypatch.setattr(public.subagent_store, "list", lambda *args: [{"artifacts": api.artifacts}])
    response = api.client.post('/v1/runs', json={'user_id': api.user_id, 'stream': False, 'agent_role': 'general_assistant',
        'content': [{'type': 'text', 'text': 'hello'}]})
    assert response.status_code == 200
    assert response.json()['artifacts'] == [artifact]
    assert response.headers['cache-control'] == 'no-store'
    for suffix in ('messages', 'subtasks'):
        response = api.client.get(f'/v1/threads/{api.thread_id}/{suffix}', params={'user_id': api.user_id})
        assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
        if suffix == 'messages':
            assert response.json()['messages'][0]['assistant']['content'] == [artifact]
        else:
            assert response.json()['tasks'][0]['artifacts'] == [artifact]


def test_public_workspace_summary_and_subtasks_use_external_business_id(api, monkeypatch):
    monkeypatch.setattr(public, "list_workspace_files", lambda settings, user, thread, path, cursor:
                        {"user_id": user, "path": path, "entries": []})
    monkeypatch.setattr(public, "preview_workspace_file", lambda settings, user, thread, path:
                        {"kind": "text", "text": "report", "user_id": user})
    monkeypatch.setattr(public, "workspace_file_content", lambda settings, user, thread, path, download:
                        {"download": download, "user_id": user})
    def summaries(user, thread, **kwargs):
        public.thread_for(user, thread)
        return {"summaries": [], "user_id": user}

    monkeypatch.setattr(public, "list_memory_summaries", summaries)
    monkeypatch.setattr(public.subagent_store, "list", lambda user, thread, version: [])
    for suffix in ["files", "files/preview", "files/content", "summaries", "subtasks"]:
        path = f"/v1/threads/{api.thread_id}/{suffix}"
        response = api.client.get(path, params={"user_id": api.user_id, "path": "/workspace/report.md"})
        assert response.status_code == 200, response.text
        assert api.client.get(path, params={"user_id": "other", "path": "/workspace/report.md"}).status_code == 404


def test_upload_and_artifact_do_not_use_workspace_auth(api, monkeypatch):
    def upload(response, file, user):
        assert user == api.user_id and file.file.read() == b"report"
        file.file.close()
        return {"type": "file", "source_file_id": "test-upload"}

    monkeypatch.setattr(public, "store_attachment", upload)
    response = api.client.post("/v1/attachments", params={"user_id": api.user_id},
                               files={"file": ("report.txt", b"report")})
    assert response.status_code == 201
    monkeypatch.setattr(public, "artifact_response", lambda token, name, *, preview: {"name": name, "preview": preview})
    response = api.client.get("/v1/artifacts/sandbox/descriptor/report.pdf")
    assert response.status_code == 200 and response.json()["preview"] is False
    response = api.client.get("/v1/artifacts/sandbox/descriptor/report.pdf?preview=true")
    assert response.status_code == 200 and response.json()["preview"] is True


def test_only_business_routes_appear_in_public_schema(api):
    paths = api.client.get("/openapi.json").json()["paths"]
    assert not any("auth" in path or "admin" in path or "_ui" in path for path in paths)
    assert api.client.get("/v1/auth/me").status_code == 404
    assert api.client.get("/v1/admin/users").status_code == 404
    assert api.client.get("/_ui/v1/auth/me").status_code == 401
    assert api.client.get("/v1/skills").status_code == 200
    assert api.client.get("/v1/subagents").status_code == 200


def test_only_current_artifact_routes_are_registered(api):
    paths = api.client.get("/openapi.json").json()["paths"]
    assert set(path for path in paths if path.startswith("/v1/artifacts/")) == {
        "/v1/artifacts/sandbox/{token}/{file_name}",
    }
