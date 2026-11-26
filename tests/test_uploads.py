import hashlib
from io import BytesIO
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from app.api import uploads
from app.auth import get_current_user
from app.errors import http_exception_handler
from app.schemas import CurrentUser, RunRequest


@pytest.fixture
def upload_api(monkeypatch):
    settings = SimpleNamespace(agent_backend="deepagents", sandbox_enabled=True, attachment_max_bytes=50 * 1024 * 1024,
        cos_bucket="frontend-123", cos_region="ap-shanghai", attachment_source_hosts=())
    state = SimpleNamespace(settings=settings, calls=[], content=None, fail=False,
                            user=CurrentUser(user_id="alice", username="alice", access_level=1, is_admin=False))

    def put(**kwargs):
        if state.fail:
            raise RuntimeError("SDK_SECRET_MUST_NOT_LEAK")
        state.calls.append(kwargs.copy())
        state.content = kwargs["Body"].read()

    def presign(**kwargs):
        state.calls.append(kwargs)
        return "https://frontend-123.cos.ap-shanghai.myqcloud.com/fixture?q-signature=test-only"

    monkeypatch.setattr(uploads, "get_settings", lambda: settings)
    monkeypatch.setattr(uploads, "cos_client", lambda *args: SimpleNamespace(put_object=put,
        get_presigned_download_url=presign))
    app = FastAPI()
    app.include_router(uploads.router)
    from fastapi import HTTPException
    app.add_exception_handler(HTTPException, http_exception_handler)
    app.dependency_overrides[get_current_user] = lambda: state.user
    state.app = app
    with TestClient(app) as client:
        state.client = client
        yield state


def test_upload_is_private_owned_and_can_be_sent_without_a_thread_id(upload_api):
    state = upload_api
    data = b"document from drag and drop"
    response = state.client.post("/v1/attachments", files={"file": ("notes.txt", data, "text/plain")})
    assert response.status_code == 201
    assert response.headers["cache-control"] == "no-store"
    body = response.json()
    assert body["type"] == "file" and body["size_bytes"] == len(data)
    assert body["expires_at"]
    assert state.content == data
    assert state.calls[0]["ACL"] == "private"
    assert state.calls[0]["Key"].startswith("frontend-uploads/" + hashlib.sha256(b"alice").hexdigest()[:24] + "/")
    assert state.calls[0]["Metadata"]["x-cos-meta-sha256"] == hashlib.sha256(data).hexdigest()
    request = RunRequest(user_id="alice", agent_role="general_assistant", content=[body])
    assert request.thread_id is None


def test_png_upload_is_validated_and_returns_image_content(upload_api):
    image = BytesIO()
    Image.new("RGB", (16, 16), "red").save(image, "PNG")
    response = upload_api.client.post("/v1/attachments", files={"file": ("image.png", image.getvalue(), "image/png")})
    assert response.status_code == 201
    assert response.json()["type"] == "image"
    assert upload_api.content == image.getvalue()


@pytest.mark.parametrize("name,data,mime,status", [
    ("../private.txt", b"a", "text/plain", 422),
    ("fake.png", b"invalid image", "image/png", 422),
    ("large.txt", b"too big", "text/plain", 413),
])
def test_invalid_uploads_never_touch_cos(upload_api, name, data, mime, status):
    if status == 413:
        upload_api.settings.attachment_max_bytes = 1
    response = upload_api.client.post("/v1/attachments", files={"file": (name, data, mime)})
    assert response.status_code == status
    assert not upload_api.calls


def test_upload_requires_login_before_cos_access(upload_api):
    upload_api.app.dependency_overrides.clear()
    assert upload_api.client.post("/v1/attachments", files={"file": ("notes.txt", b"a")}).status_code == 401
    assert not upload_api.calls


def test_upload_fails_cleanly_when_sandbox_or_source_host_is_unavailable(upload_api):
    upload_api.settings.sandbox_enabled = False
    assert upload_api.client.post("/v1/attachments", files={"file": ("notes.txt", b"a")}).status_code == 503
    upload_api.settings.sandbox_enabled = True
    upload_api.settings.attachment_source_hosts = ("another-123.cos.ap-shanghai.myqcloud.com",)
    assert upload_api.client.post("/v1/attachments", files={"file": ("notes.txt", b"a")}).status_code == 503
    assert not upload_api.calls


def test_storage_errors_never_expose_credentials(upload_api):
    upload_api.fail = True
    response = upload_api.client.post("/v1/attachments", files={"file": ("notes.txt", b"a")})
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "ATTACHMENT_UPLOAD_FAILED"
    assert "SDK_SECRET" not in response.text
