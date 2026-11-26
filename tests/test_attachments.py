import asyncio
import base64
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import logging
from types import SimpleNamespace

import httpx
from PIL import Image
import pytest

from app import attachments
from app.errors import AppError, preflight_image_downloads
from app.model_messages import to_model_message
from app.schemas import RunRequest


HOST = "frontend-123.cos.ap-shanghai.myqcloud.com"
SOURCE = f"https://{HOST}/files/material.txt?q-signature=secret"
SCOPE = dict(user_id="alice", thread_id="thread_owned", run_id="run_test")


class Missing(Exception):
    def get_status_code(self):
        return 404


@pytest.fixture
def importer(monkeypatch):
    settings = SimpleNamespace(cos_bucket="frontend-123", cos_region="ap-shanghai",
        cos_secret_id="unit-only", cos_secret_key="unit-only", sandbox_cos_bucket="sandbox-123",
        sandbox_cos_region="ap-shanghai", sandbox_cos_path="data/{reuse_key}",
        attachment_source_hosts=(HOST,), attachment_max_bytes=1024 * 1024,
        agent_backend="deepagents", sandbox_enabled=True, sandbox_user="user")
    state = SimpleNamespace(settings=settings, body=b"material: unique-code-421\n", calls=[], objects={},
                            metadata={}, source_status=200, headers={}, visible=True, writes=[])

    def head_object(Bucket, Key):
        assert Bucket == "sandbox-123"
        if Key not in state.objects:
            raise Missing()
        return {"Content-Length": str(len(state.objects[Key])), **state.metadata.get(Key, {})}

    def put_object(**kwargs):
        state.calls.append(kwargs.copy())
        key = kwargs["Key"]
        state.objects[key] = kwargs["Body"].read()
        state.metadata[key] = {"x-cos-meta-sha256": kwargs["Metadata"]["x-cos-meta-sha256"]}

    client = SimpleNamespace(head_object=head_object, put_object=put_object,
                             put_object_acl=lambda **kwargs: state.calls.append(kwargs))
    monkeypatch.setattr(attachments, "cos_client", lambda *args, **kwargs: client)

    def serve(request):
        state.calls.append({"source_host": request.url.host})
        return httpx.Response(state.source_status, content=state.body, headers=state.headers)

    original_client = httpx.Client
    monkeypatch.setattr(attachments.httpx, "Client", lambda **kwargs:
                        original_client(transport=httpx.MockTransport(serve), **kwargs))

    def write(path, file, **kwargs):
        state.writes.append(path)
        key = "data/thread_owned/" + path.removeprefix("/workspace/")
        state.objects[key] = file.read()
        state.visible = True

    @contextmanager
    def operation(scope, skills):
        assert scope == SCOPE
        yield SimpleNamespace(files=SimpleNamespace(write=write))

    state.manager = SimpleNamespace(store=SimpleNamespace(get=lambda *args: None), operation=operation,
        provider=SimpleNamespace(run=lambda *args, **kwargs:
            SimpleNamespace(exit_code=0, stdout="True\n" if state.visible else "False\n"),
            flush=lambda *args: None))
    return state


def run(state, content):
    return attachments.import_attachments(state.settings, state.manager, SCOPE, content)


def test_cross_bucket_import_has_owned_path_private_acl_and_stable_history(importer):
    source = dict(type="file", url=SOURCE, file_name="材料.txt", size_bytes=len(importer.body))
    block = run(importer, [source])[0]
    assert block["path"].startswith("/workspace/uploads/")
    assert block["object_key"].startswith("data/thread_owned/uploads/")
    assert importer.objects[block["object_key"]] == importer.body
    assert block["sha256"] == hashlib.sha256(importer.body).hexdigest()
    assert all(call["ACL"] == "private" for call in importer.calls if "ACL" in call)
    assert "q-signature" not in json.dumps(attachments.stored_content([block]))
    assert block["url"].startswith("/v1/threads/thread_owned/files/content?path=")
    assert block["url"].endswith("&download=true")
    message = to_model_message("user", [block])
    assert block["path"] in message["content"][0]["text"]
    assert SOURCE not in str(message)


def test_identical_retry_reuses_destination_even_with_renewed_source_signature(importer):
    content = dict(type="file", url=SOURCE, file_name="material.txt")
    first = run(importer, [content])[0]
    content["url"] = SOURCE.replace("secret", "renewed")
    second = run(importer, [content])[0]
    assert first["path"] == second["path"]
    assert len([call for call in importer.calls if "Body" in call]) == 1


def test_source_signatures_do_not_enter_http_client_logs(importer, caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    run(importer, [dict(type="file", url=SOURCE, file_name="material.txt")])
    assert "q-signature" not in caplog.text
    logging.getLogger("httpx").info("Other requests retain their logs")
    assert "Other requests retain their logs" in caplog.text


def test_legacy_external_image_queries_are_preserved():
    block = dict(type="image", url="https://images.example.com/photo.png?resize=200&token=legacy")
    assert attachments.stored_content([block]) == [block]


def test_changed_source_gets_a_new_immutable_destination(importer):
    content = dict(type="file", url=SOURCE, file_name="material.txt")
    first = run(importer, [content])[0]
    importer.body = b"new revision"
    second = run(importer, [content])[0]
    assert first["path"] != second["path"]
    assert importer.objects[first["object_key"]] != importer.objects[second["object_key"]]


def test_existing_session_storage_mapping_is_preserved(importer):
    importer.manager.store.get = lambda *args: {"storage_key": "old_mapping"}
    block = run(importer, [dict(type="file", url=SOURCE, file_name="material.txt")])[0]
    assert block["object_key"].startswith("data/old_mapping/")


def test_running_mount_negative_cache_is_repaired_before_agent_dispatch(importer):
    importer.visible = False
    block = run(importer, [dict(type="file", url=SOURCE, file_name="material.txt")])[0]
    assert importer.writes == [block["path"]]
    assert importer.objects[block["object_key"]] == importer.body


def test_images_are_real_visual_input_and_never_persist_inline_bytes(importer):
    buffer = BytesIO()
    Image.new("RGB", (32, 32), "red").save(buffer, "PNG")
    importer.body = buffer.getvalue()
    block = run(importer, [dict(type="image", url=SOURCE, file_name="reference.png")])[0]
    message = to_model_message("user", [block])
    image_url = message["content"][-1]["image_url"]["url"]
    assert base64.b64decode(image_url.split(",")[1]) == importer.body
    assert "_model_url" not in attachments.stored_content([block])[0]
    assert "download=true" not in block["url"]
    preflight_image_downloads([block])  # Stable authenticated local URLs aren't fetched as external images.


@pytest.mark.parametrize("url", [
    "http://" + HOST + "/file.txt", "https://127.0.0.1/file.txt",
    "https://" + HOST + ".attacker.test/file.txt", "https://user:pass@" + HOST + "/file.txt",
    "https://" + HOST + ":443/file.txt", "https://" + HOST + "/file.txt#fragment",
])
def test_untrusted_sources_are_rejected_before_any_io(importer, url):
    with pytest.raises(AppError, match="地址或文件名无效"):
        run(importer, [dict(type="file", url=url, file_name="file.txt")])
    assert not importer.calls


@pytest.mark.parametrize("name", ["../file.txt", "/workspace/file.txt", "a\\b.txt", "a\n.txt"])
def test_frontend_names_cannot_select_a_sandbox_path(importer, name):
    with pytest.raises(AppError):
        run(importer, [dict(type="file", url=SOURCE, file_name=name)])
    assert not importer.calls


@pytest.mark.parametrize("failure", ["oversize", "size_mismatch", "redirect", "expired", "invalid_image"])
def test_invalid_downloads_never_write_to_destination(importer, failure):
    block = dict(type="file", url=SOURCE, file_name="material.txt")
    if failure == "oversize":
        importer.settings.attachment_max_bytes = 1
    elif failure == "size_mismatch":
        block["size_bytes"] = 999
    elif failure == "redirect":
        importer.source_status = 302
        importer.headers = {"location": "http://127.0.0.1/private"}
    elif failure == "expired":
        importer.source_status = 403
    else:
        block.update(type="image", file_name="fake.png")
    with pytest.raises(AppError) as caught:
        run(importer, [block])
    assert "secret" not in str(caught.value)
    assert not importer.objects


def test_request_accepts_frontend_download_url_but_not_internal_model_or_path_fields():
    request = RunRequest(user_id="alice", agent_role="general_assistant", content=[dict(
        type="file", download_url=SOURCE, file_name="material.txt", path="/etc/passwd",
        _model_url="https://evil.test/image")])
    block = request.content[0].model_dump(exclude_none=True)
    assert block["url"] == SOURCE
    assert "path" not in block and "_model_url" not in block
    assert "secret" not in json.dumps(attachments.stored_content([block]))


@pytest.mark.parametrize("stream", [False, True])
def test_run_imports_after_thread_creation_before_model_and_persists_owned_links(monkeypatch, stream):
    from app.services import RunService
    import app.services as services

    captured = {"saved": [], "models": []}
    service = RunService()
    service._run_guard = SimpleNamespace(thread=dict(thread_id="thread_owned", context_version=1),
        scope=SCOPE, run_id="run_test")

    async def noop(*args):
        pass

    async def db_event(name, operation, *args, **kwargs):
        if name == "next_sequence":
            return 1
        if name == "save_user_message":
            captured["saved"].append(args[5])
        if name == "fail_run":
            pytest.fail("Import/run should succeed")

    def import_files(settings, manager, scope, content, skill_files):
        assert scope["thread_id"] == "thread_owned"
        assert "secret" not in json.dumps(captured["saved"])
        return [dict(type="file", attachment_id="att_owned", path="/workspace/uploads/material.txt",
                     file_name="material.txt", url="/v1/threads/thread_owned/files/content?path=owned")]

    async def invoke(messages, *args):
        captured["models"].append(messages)
        return {"message": "read complete", "usage": {}}

    async def events(messages, *args):
        captured["models"].append(messages)
        yield {"type": "text", "text": "read complete"}

    monkeypatch.setattr(services, "_db_event", db_event)
    monkeypatch.setattr(services, "_attach_request_context", noop)
    monkeypatch.setattr(services, "log_agent_event", lambda **kw: None)
    monkeypatch.setattr(services, "import_attachments", import_files)
    monkeypatch.setattr(services.runtime, "get_sandbox_manager", lambda: object())
    monkeypatch.setattr("app.sandbox.backend.selected_skills_backend", lambda *a: (None, ()))
    for name in ("prepare_run", "finish_run", "sync_sandbox"):
        monkeypatch.setattr(service, name, noop)
    service.agent = SimpleNamespace(ainvoke=invoke, astream_events=events)

    async def allow(*args):
        return {"blocked": False}

    service.model_guard = SimpleNamespace(check=allow)
    request = RunRequest(user_id="alice", agent_role="general_assistant", stream=stream,
                         content=[dict(type="file", url=SOURCE, file_name="material.txt")])

    async def collect():
        if stream:
            result = [event async for event in service.run_stream(request)]
            assert result[0][0] == "run.started"
            assert result[1][0] == "attachments.imported"
            assert result[-1][0] == "run.completed"
        else:
            assert (await service.run_json(request)).status == "completed"

    asyncio.run(collect())
    assert captured["saved"][-1][0]["path"].startswith("/workspace/")
    assert "/workspace/uploads/material.txt" in str(captured["models"])
