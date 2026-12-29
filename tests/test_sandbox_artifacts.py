import asyncio
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.errors import AppError, ErrorCode
from app.sandbox.artifacts import ManifestValidationError, SandboxFilePublisher
from app.skill_tools import SkillToolRegistry
from app.tool_sse import artifacts_from_tool_trace
from sandbox_helpers import sandbox


@pytest.fixture
def delivery(sandbox, monkeypatch):
    for name, value in dict(cos_bucket="test-123", cos_region="ap-guangzhou", cos_secret_id="test-id",
        cos_secret_key="never-upload-secret", ppt_upload_prefix="presentations",
        sandbox_cos_path="mounted/${reuse_key}", sandbox_cos_bucket="sandbox-123", sandbox_cos_region="ap-shanghai",
        ppt_preview_enabled=False, image_generation_enabled=False, max_tool_calls=10).items():
        setattr(sandbox.config, name, value)
    scope = dict(user_id="alice", thread_id="thread_alice", run_id="run-ppt")
    with sandbox.manager.operation(scope) as handle:
        pass
    objects, heads, reads = {}, [], []
    original_read = handle.files.read

    def read(path, **kwargs):
        reads.append(path)
        return original_read(path, **kwargs)

    handle.files.read = read

    def flush(handle):
        for path in handle.directory.rglob("*"):
            if path.is_file() and not path.is_symlink():
                key = "mounted/" + handle.directory.name + "/" + path.relative_to(handle.directory).as_posix()
                objects[("sandbox-123", key)] = path.read_bytes()

    def head_object(*, Bucket, Key):
        heads.append((Bucket, Key))
        content = objects[(Bucket, Key)]
        return {"Content-Length": str(len(content)), "ETag": hashlib.md5(content).hexdigest()}

    client = SimpleNamespace(head_object=head_object)
    monkeypatch.setattr(sandbox.provider, "flush", flush)
    monkeypatch.setattr("app.sandbox.artifacts.cos_client", lambda settings, region: client)
    # Publication must never use the uploader, even when mapping or visibility fails.
    monkeypatch.setattr("app.object_storage.upload_file", lambda *args, **kwargs: pytest.fail("Unexpected upload"))
    sandbox.scope, sandbox.handle = scope, handle
    sandbox.objects, sandbox.heads, sandbox.reads, sandbox.client = objects, heads, reads, client

    return sandbox


def stage(delivery, *, path="/workspace/report.pptx", preview=True):
    delivery.handle.files.write(path, b"PK\x03\x04 test-deck")
    file = dict(path=path, slide_count=3, theme="business", theme_name="商务蓝")
    if preview:
        delivery.handle.files.write("/workspace/preview.pdf", b"%PDF-1.7 test")
        file.update(preview_status="ready", preview_path="/workspace/preview.pdf")
    delivery.handle.files.write("/workspace/manifest.json", json.dumps({"version": 1, "files": [file]}))


def callback(result, name="publish_sandbox_files", status="completed"):
    return {"role": "tool_callback", "content": [{"tool_name": name, "tool_call_id": "delivery",
        "status": status, "result": {"type": "json", "content": result}}]}


def test_publication_preserves_preview_and_cannot_read_another_session(delivery):
    stage(delivery)
    result = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert delivery.heads == [("sandbox-123", "mounted/thread_alice/report.pptx"),
                              ("sandbox-123", "mounted/thread_alice/preview.pdf")]
    assert delivery.reads == ["/workspace/manifest.json"]
    assert result["files"][0]["url"].startswith("/v1/artifacts/sandbox/")
    file = result["files"][0]
    assert file["preview_status"] == "ready" and file["preview_url"].endswith("/preview.pdf")
    assert file["slide_count"] == 3 and file["id"].startswith("ppt_")
    artifact = artifacts_from_tool_trace(callback(result))[0]
    assert artifact["metadata"]["preview_url"] == file["preview_url"]
    with pytest.raises(Exception):
        SandboxFilePublisher(delivery.manager).publish(dict(user_id="bob", thread_id="thread_bob", run_id="other"),
                                                      "/workspace/manifest.json")
    assert len(delivery.heads) == 2


def test_pdf_report_publishes_with_download_and_inline_preview(delivery, artifact_client):
    path = "/workspace/script-evaluation/report.pdf"
    delivery.handle.files.write(path, b"%PDF-1.7 test-report")
    manifest = "/workspace/script-evaluation/report.manifest.json"
    delivery.handle.files.write(manifest, json.dumps({"version": 1, "files": [{"path": path}]}))
    result = SandboxFilePublisher(delivery.manager).publish(delivery.scope, manifest)
    file = result["files"][0]
    assert result["status"] == "succeeded"
    assert file["mime_type"] == "application/pdf" and file["file_name"] == "报告.pdf"
    assert file["url"].startswith("/v1/artifacts/sandbox/")
    assert file["preview_status"] == "ready"
    assert file["preview_mime_type"] == "application/pdf"
    assert file["preview_url"] != file["url"]
    artifact = artifacts_from_tool_trace(callback(result))[0]
    assert artifact["type"] == "file" and artifact["metadata"]["url"] == file["url"]
    assert artifact["metadata"]["preview_url"] == file["preview_url"]

    from urllib.parse import unquote

    def presign(**kwargs):
        assert kwargs["Key"].endswith("/report.pdf")
        assert unquote(kwargs["Params"]["response-content-disposition"]).endswith("报告.pdf")
        return "https://sandbox-123.cos.ap-shanghai.myqcloud.com/report.pdf"

    delivery.client.get_presigned_download_url = presign
    assert artifact_client.get(file["url"], follow_redirects=False).status_code == 307


@pytest.mark.parametrize("content,fields", [
    (json.dumps({"version": 1, "files": [{"path": "/workspace/jaychou.pdf", "name": "never-upload-secret"}],
                 "preview_status": "ready", "preview_path": "/workspace/jaychou.pdf"}),
     ["files.0.name", "preview_status", "preview_path"]),
    ('{"version":1,"files":[', ["JSON"]),
    (json.dumps({"version": 1, "files": [{"path": "/etc/passwd"}]}), ["files[0].path"]),
    (json.dumps({"version": 1, "files": [{"path": "/workspace/report.csv",
                                          "preview_path": "/workspace/preview.pdf"}]}),
     ["files[0].preview_path"]),
])
def test_invalid_manifest_returns_specific_correctable_error_before_publication(delivery, content, fields):
    delivery.handle.files.write("/workspace/manifest.json", content)
    with pytest.raises(ManifestValidationError) as caught:
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    error = caught.value
    assert error.code == ErrorCode.TOOL_CALL_FAILED and error.retryable
    assert all(field in error.message for field in fields)
    assert "无需重新生成" in error.message and "publish_sandbox_files" in error.message
    assert "never-upload-secret" not in error.message
    assert not delivery.heads and not delivery.objects


@pytest.mark.parametrize("path", ["/etc/passwd", "/workspace/../secret", "relative.txt"])
def test_invalid_workspace_paths_never_upload(delivery, path):
    delivery.handle.files.write("/workspace/manifest.json", json.dumps({"version": 1, "files": [{"path": path}]}))
    with pytest.raises(Exception):
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert not delivery.heads


def test_preview_lookup_failure_still_delivers_deck(delivery, monkeypatch):
    stage(delivery)
    original = delivery.client.head_object

    def head_object(*, Bucket, Key):
        if Key.endswith(".pdf"):
            raise RuntimeError("private credentials")
        return original(Bucket=Bucket, Key=Key)

    monkeypatch.setattr(delivery.client, "head_object", head_object)
    result = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert result["files"][0]["preview_status"] == "unavailable"
    assert "private credentials" not in json.dumps(result)


def test_outside_symlink_and_oversized_file_are_rejected(delivery, tmp_path, monkeypatch):
    from app.sandbox import artifacts
    stage(delivery, preview=False)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"secret")
    target = delivery.handle.directory / "report.pptx"
    target.unlink()
    target.symlink_to(outside)
    with pytest.raises(Exception):
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert not delivery.heads
    target.unlink()
    target.write_bytes(b"PK\x03\x04 too big")
    monkeypatch.setattr(artifacts, "MAX_FILE_BYTES", 4)
    with pytest.raises(Exception):
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert not delivery.heads


def test_registration_preserves_mcp_and_ppt_package_excludes_credentials(delivery):
    from app.sandbox.backend import selected_skills_backend
    config = delivery.config
    config.agent_filesystem_root = str(Path(__file__).resolve().parents[1])
    assert [tool.__name__ for tool in SkillToolRegistry(config).tools_for(("ppt-generation",))] == ["submit_presentation"]
    assert [tool.__name__ for tool in SkillToolRegistry(config).tools_for(("enterprise-policy",))] == ["search_enterprise_policy"]
    _, files = selected_skills_backend(config, ("ppt-generation",))
    package = dict(files)
    assert "/skills/ppt-generation/scripts/render.py" in package
    assert "/skills/ppt-generation/scripts/tools.py" in package
    assert all(b"never-upload-secret" not in content for _, content in files)
    assert json.loads(package["/skills/ppt-generation/runtime.json"])["image_host"] == "test-123.cos.ap-guangzhou.myqcloud.com"


def test_file_publication_callbacks_use_artifact_format():
    name = "publish_sandbox_files"
    result = {"status": "succeeded", "files": [{"url": "https://example.com/a.pptx"}]}
    assert artifacts_from_tool_trace(callback(result, name))[0]["type"] == "file"
    assert not artifacts_from_tool_trace(callback(result, name, "error"))
    assert not artifacts_from_tool_trace(callback({**result, "status": "failed"}, name))


def test_shared_uploader_preserves_ppt_mime_and_filename(monkeypatch, tmp_path):
    import qcloud_cos
    from app.config import Settings
    from app.object_storage import upload_file
    captured = {}
    monkeypatch.setattr(qcloud_cos, "CosS3Client", lambda config: SimpleNamespace(
        upload_file=lambda **kwargs: captured.update(kwargs)))
    settings = Settings()
    settings.cos_bucket, settings.cos_region = "test-123", "ap-shanghai"
    settings.cos_secret_id, settings.cos_secret_key = "test-id", "test-secret"
    path = tmp_path / "季度报告.pptx"
    path.write_bytes(b"pptx")
    result = upload_file(settings, path, "presentations/季度报告.pptx")
    assert captured["ContentType"] == "application/vnd.openxmlformats-officedocument.presentationml.presentation"
    assert captured["ContentDisposition"].startswith("attachment; filename*=UTF-8''")
    assert "%E5" in result["url"]


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("repair_manifest", [False, True])
def test_main_agent_delivery_reaches_api_and_saved_history(delivery, monkeypatch, stream, repair_manifest):
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from app.agent import AgentClient
    from app.runtime import AgentRuntime
    from app.schemas import RunRequest
    from app.services import RunService

    stage(delivery)
    config = delivery.config
    config.agent_filesystem_root = str(Path(__file__).resolve().parents[1])
    received = []

    publish_call = {"name": "publish_sandbox_files", "args": {"manifest_path": "/workspace/manifest.json"},
                    "id": "delivery"}
    responses = []
    if repair_manifest:
        delivery.handle.files.write("/workspace/jaychou.pdf", b"%PDF-1.7 existing-report")
        invalid = json.dumps({"version": 1, "files": [{"path": "/workspace/jaychou.pdf", "name": "报告.pdf"}],
                              "preview_status": "ready", "preview_path": "/workspace/jaychou.pdf"})
        delivery.handle.files.write("/workspace/manifest.json", invalid)
        repair_command = (
            "python3 - <<'PY'\n"
            "import json\nfrom pathlib import Path\n"
            "path = Path('/workspace/manifest.json')\n"
            "manifest = json.loads(path.read_text())\n"
            "corrected = {'version': 1, 'files': [{'path': manifest['files'][0]['path']}]}\n"
            "path.write_text(json.dumps(corrected))\nPY"
        )
        responses = [
            AIMessage(content="", tool_calls=[{**publish_call, "id": "invalid-delivery"}]),
            AIMessage(content="", tool_calls=[{"name": "execute", "args": {"command": repair_command},
                "id": "repair-manifest"}]),
        ]
    responses += [AIMessage(content="", tool_calls=[publish_call]), AIMessage(content="文件已生成，请下载。")]

    class ToolModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            names = {tool.name for tool in tools}
            assert "publish_sandbox_files" in names and "execute" in names and "generate_ppt" not in names
            return self

        def _generate(self, messages, *args, **kwargs):
            received.append(list(messages))
            return super()._generate(messages, *args, **kwargs)

    model = ToolModel(responses=responses)
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = delivery.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda _: [])
    monkeypatch.setattr("app.agent.runtime", runtime)
    monkeypatch.setattr("app.services.runtime", runtime)
    monkeypatch.setattr("app.services.log_agent_event", lambda **kwargs: None)
    # Agent config normally gets the Run ID from request observability context.
    from app.observability import run_id_var
    saved = {}

    async def db(name, operation, *args, **kwargs):
        if name == "next_sequence":
            return 1
        if name == "save_assistant_message":
            saved["content"] = args[5]
        if name == "save_trace_messages":
            saved["traces"] = args[4]

    async def noop(*args):
        pass

    async def allow(*args):
        return {"blocked": False, "action": "allow"}

    monkeypatch.setattr("app.services._db_event", db)
    monkeypatch.setattr("app.services._attach_request_context", noop)
    service = RunService()
    service._run_guard = SimpleNamespace(thread={"thread_id": "thread_alice", "context_version": 1,
        "active_skill_ids": ["ppt-generation"]}, run_id="run-ppt")
    for name in ("prepare_run", "sync_sandbox", "finish_run"):
        monkeypatch.setattr(service, name, noop)
    service.agent = AgentClient(config)
    service.model_guard = SimpleNamespace(check=allow)
    request = RunRequest(user_id="alice", thread_id="thread_alice", content=[{"type": "text", "text": "交付PPT"}])

    async def run():
        token = run_id_var.set("run-ppt")
        try:
            if stream:
                events = [event async for event in service.run_stream(request)]
                assert events[-1][0] == "run.completed", events[-1]
                assert "".join(data["text"] for event, data in events if event == "message.delta") == events[-1][1]["message"]
                assert len([data for event, data in events if event == "artifact.created"]) == 1
                failures = [data for event, data in events if event == "tool.call.failed"]
                assert len(failures) == int(repair_manifest)
                if failures:
                    assert failures[0]["tool_call_id"] == "invalid-delivery"
                    assert failures[0]["error"]["code"] == "TOOL_CALL_FAILED"
                return events[-1][1]
            result = await service.run_json(request)
            assert result.status == "completed", result
            return result.model_dump()
        finally:
            run_id_var.reset(token)

    response = asyncio.run(run())
    assert response["artifacts"], json.dumps(saved.get("traces"), ensure_ascii=False)
    file = response["artifacts"][0]
    assert file["metadata"]["url"] not in response["message"]
    assert saved["content"][0]["text"] == response["message"]
    receipt = received[-1][-1].content
    assert file["artifact_id"] in receipt and "/v1/artifacts/" not in receipt
    assert file["metadata"]["preview_url"].endswith("/jaychou.pdf" if repair_manifest else "/preview.pdf")
    assert saved["content"][-1]["metadata"] == file["metadata"]
    if repair_manifest:
        error_message = received[1][-1]
        assert error_message.type == "tool" and error_message.status == "error"
        assert "files.0.name" in error_message.content and "无需重新生成" in error_message.content
        assert file["metadata"]["mime_type"] == "application/pdf"
        assert delivery.handle.files.read("/workspace/jaychou.pdf") == b"%PDF-1.7 existing-report"
        failed_trace = next(message for message in saved["traces"] if message["role"] == "tool_callback")
        assert failed_trace["content"][0]["status"] == "error"
    child = runtime.deep_agent_kwargs(["/skills/ppt-generation/"], ("ppt-generation",), child=True)
    assert "publish_sandbox_files" not in {getattr(tool, "__name__", "") for tool in child["tools"]}


@pytest.mark.parametrize("mode", ["invoke", "ainvoke", "stream"])
@pytest.mark.parametrize("failure", ["transport", "timeout"])
def test_delivery_infrastructure_failures_still_stop_agent(delivery, monkeypatch, mode, failure):
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from app.runtime import AgentRuntime

    stage(delivery)
    config = delivery.config
    calls = []

    class ToolModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, *args, **kwargs):
            calls.append(messages)
            return super()._generate(messages, *args, **kwargs)

    model = ToolModel(responses=[AIMessage(content="", tool_calls=[{
        "name": "publish_sandbox_files", "args": {"manifest_path": "/workspace/manifest.json"}, "id": "delivery"}])])
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = delivery.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda _: [])

    def fail(handle):
        if failure == "timeout":
            raise AppError(ErrorCode.TOOL_CALL_FAILED, "沙箱命令等待结果超时", False)
        raise RuntimeError("private SDK details")

    monkeypatch.setattr(delivery.provider, "flush", fail)
    graph = runtime.get_agent([])
    options = runtime.config("alice", "thread_alice")
    options["configurable"]["sandbox_scope"] = delivery.scope
    inputs = {"messages": [{"role": "user", "content": "交付文件"}]}
    with pytest.raises(AppError) as caught:
        if mode == "invoke":
            graph.invoke(inputs, options)
        elif mode == "ainvoke":
            asyncio.run(graph.ainvoke(inputs, options))
        else:
            list(graph.stream(inputs, options, stream_mode=["messages", "updates"]))
    assert caught.value.code == (ErrorCode.TOOL_CALL_FAILED if failure == "timeout" else ErrorCode.SANDBOX_UNAVAILABLE)
    assert not caught.value.retryable
    assert "private SDK details" not in caught.value.message
    assert len(calls) == 1


def test_nested_unicode_file_maps_to_mounted_bucket_and_resolves_internal_symlink(delivery):
    from app.sandbox.delivery import decode_artifact
    stage(delivery, path="/workspace/报表/季度.csv", preview=False)
    alias = delivery.handle.directory / "alias.csv"
    alias.symlink_to(delivery.handle.directory / "报表/季度.csv")
    delivery.handle.files.write("/workspace/manifest.json", json.dumps({"version": 1, "files": [
        {"path": "/workspace/alias.csv"}]}))
    result = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    file = result["files"][0]
    descriptor = decode_artifact(delivery.config, file["url"].split("/")[-2])
    assert descriptor["key"] == "mounted/thread_alice/报表/季度.csv"
    assert descriptor["bucket"] == "sandbox-123" and descriptor["region"] == "ap-shanghai"
    assert file["file_name"] == "alias.csv" and file["mime_type"] == "text/csv"
    assert delivery.reads == ["/workspace/manifest.json"]


@pytest.mark.parametrize("pattern", ["", "mounted", "mounted/${reuse_key}/../x", "${reuse_key}/${reuse_key}",
                                      "${metadata.thread_id}", "${reuse_key}/x/${other}"])
def test_missing_or_invalid_mount_mapping_fails_without_reading_files(delivery, pattern):
    delivery.config.sandbox_cos_path = pattern
    stage(delivery)
    with pytest.raises(Exception, match="SANDBOX_COS_PATH"):
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert not delivery.heads and not delivery.reads


def test_unsynced_cos_object_does_not_produce_download_link(delivery, monkeypatch):
    stage(delivery)
    monkeypatch.setattr(delivery.client, "head_object", lambda **kwargs: {"Content-Length": "0", "ETag": "old"})
    monkeypatch.setattr("app.sandbox.artifacts.time.sleep", lambda _: None)
    with pytest.raises(Exception):
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")


def test_cos_visibility_retry_and_flush_failure(delivery, monkeypatch):
    stage(delivery, preview=False)
    head = delivery.client.head_object
    attempts = []

    def delayed(**kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            return {"Content-Length": "0", "ETag": "old"}
        return head(**kwargs)

    monkeypatch.setattr(delivery.client, "head_object", delayed)
    monkeypatch.setattr("app.sandbox.artifacts.time.sleep", lambda _: None)
    assert SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["status"] == "succeeded"
    assert len(attempts) == 2

    def failed_flush(handle):
        raise RuntimeError("sync failed")

    monkeypatch.setattr(delivery.provider, "flush", failed_flush)
    delivery.heads.clear()
    with pytest.raises(Exception):
        SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")
    assert not delivery.heads


@pytest.fixture
def artifact_client(delivery, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.api import artifacts
    from app.auth import get_current_user
    from app.schemas import CurrentUser

    monkeypatch.setattr(artifacts, "get_settings", lambda: delivery.config)
    monkeypatch.setattr(artifacts, "cos_client", lambda settings, region: delivery.client)
    monkeypatch.setattr(artifacts.business_store, "get_thread", lambda user, thread:
                        {"thread_id": thread} if (user, thread) == ("alice", "thread_alice") else None)
    app = FastAPI()
    app.include_router(artifacts.router)
    delivery.user = CurrentUser(user_id="alice", username="alice", access_level=1, is_admin=False)
    app.dependency_overrides[get_current_user] = lambda: delivery.user
    with TestClient(app) as client:
        delivery.app = app
        yield client


def test_authenticated_download_refreshes_short_lived_cos_signature(artifact_client, delivery):
    stage(delivery, preview=False)
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    signatures = []

    def presign(**kwargs):
        signatures.append(kwargs)
        return "https://sandbox-123.cos.ap-shanghai.myqcloud.com/report.pptx?signature=" + str(len(signatures))

    delivery.client.get_presigned_download_url = presign
    for index in range(2):
        response = artifact_client.get(file["url"], follow_redirects=False)
        assert response.status_code == 307
        assert response.headers["location"].endswith("signature=" + str(index + 1))
        assert response.headers["cache-control"] == "no-store"
    assert signatures[0]["Bucket"] == "sandbox-123"
    assert signatures[0]["Key"] == "mounted/thread_alice/report.pptx"
    assert signatures[0]["Expired"] == 300
    assert signatures[0]["Params"]["response-content-disposition"].startswith("attachment;")


def test_download_denies_other_user_tampered_link_and_deleted_thread(artifact_client, delivery, monkeypatch):
    from app.api import artifacts
    stage(delivery, preview=False)
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    # No COS call may occur on an unauthorized or invalid request.
    monkeypatch.setattr(delivery.client, "head_object", lambda **kwargs: pytest.fail("Unauthorized COS access"))
    delivery.user = delivery.user.model_copy(update={"user_id": "bob"})
    assert artifact_client.get(file["url"]).status_code == 404
    delivery.user = delivery.user.model_copy(update={"user_id": "alice"})
    assert artifact_client.get(file["url"].replace("/report.pptx", "/other.pptx")).status_code == 404
    token = file["url"].split("/")[-2]
    tampered = ("a" if token[0] != "a" else "b") + token[1:]
    assert artifact_client.get(file["url"].replace(token, tampered)).status_code == 400
    monkeypatch.setattr(artifacts.business_store, "get_thread", lambda *args: None)
    assert artifact_client.get(file["url"]).status_code == 404
    from app.auth import get_current_user
    delivery.app.dependency_overrides.pop(get_current_user)
    assert artifact_client.get(file["url"]).status_code == 401


def test_overwritten_file_is_reported_instead_of_silently_serving_new_content(artifact_client, delivery):
    stage(delivery, preview=False)
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    delivery.objects[("sandbox-123", "mounted/thread_alice/report.pptx")] = b"changed"
    assert artifact_client.get(file["url"], follow_redirects=False).status_code == 409


def test_private_mounted_pdf_preview_is_proxied_inline_and_stream_closed(artifact_client, delivery):
    stage(delivery)
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    closed = []

    def get_object(*, Bucket, Key, IfMatch):
        content = delivery.objects[(Bucket, Key)]
        assert IfMatch == hashlib.md5(content).hexdigest()
        return {"Body": SimpleNamespace(get_stream=lambda **kwargs: iter([content]),
                get_raw_stream=lambda: SimpleNamespace(close=lambda: closed.append(True)))}

    delivery.client.get_object = get_object
    response = artifact_client.get(file["preview_url"])
    assert response.status_code == 200 and response.content == b"%PDF-1.7 test"
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"].startswith("inline;")
    assert closed == [True]


def test_original_pdf_preview_supports_historical_download_links(artifact_client, delivery):
    path = "/workspace/report.pdf"
    content = b"%PDF-1.7 report"
    delivery.handle.files.write(path, content)
    delivery.handle.files.write("/workspace/manifest.json", json.dumps({"version": 1, "files": [{"path": path}]}))
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    closed = []

    def get_object(*, Bucket, Key, IfMatch):
        assert IfMatch == hashlib.md5(content).hexdigest()
        assert delivery.objects[(Bucket, Key)] == content
        return {"Body": SimpleNamespace(get_stream=lambda **kwargs: iter([content]),
            get_raw_stream=lambda: SimpleNamespace(close=lambda: closed.append(True)))}

    delivery.client.get_object = get_object
    for url in (file["url"] + "?preview=true", file["preview_url"]):
        response = artifact_client.get(url)
        assert response.status_code == 200 and response.content == content
        assert response.headers["content-type"] == "application/pdf"
        assert response.headers["content-disposition"].startswith("inline;")
        assert response.headers["cache-control"] == "private, no-store"
    assert closed == [True, True]
    delivery.client.get_presigned_download_url = lambda **kwargs: "https://storage.example/report.pdf"
    assert artifact_client.get(file["url"], follow_redirects=False).status_code == 307
    delivery.user = delivery.user.model_copy(update={"user_id": "bob"})
    assert artifact_client.get(file["url"] + "?preview=true").status_code == 404


def test_preview_query_cannot_embed_non_pdf_downloads(artifact_client, delivery):
    stage(delivery, preview=False)
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    assert artifact_client.get(file["url"] + "?preview=true").status_code == 400


def test_invalid_or_oversized_mounted_pdf_is_rejected_and_stream_closed(artifact_client, delivery, monkeypatch):
    from app.api import artifacts
    stage(delivery)
    file = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    closed = []
    delivery.client.get_object = lambda **kwargs: {"Body": SimpleNamespace(
        get_stream=lambda **kwargs: iter([b"<html>bad!!</html>"]),
        get_raw_stream=lambda: SimpleNamespace(close=lambda: closed.append(True)))}
    assert artifact_client.get(file["preview_url"]).status_code == 502
    assert closed == [True]
    monkeypatch.setattr(artifacts, "MAX_PREVIEW_BYTES", 5)
    assert artifact_client.get(file["preview_url"]).status_code == 400


@pytest.mark.parametrize("url", ["/v1/artifacts/sandbox/invalid/a.csv", "//evil.example/a.csv", "/etc/passwd"])
def test_artifact_pipeline_rejects_unrecognized_relative_links(url):
    assert artifacts_from_tool_trace(callback({"status": "succeeded", "files": [{"url": url}]})) == []


def test_dotenv_mount_mapping_keeps_reuse_placeholder(delivery):
    from io import StringIO
    from dotenv import dotenv_values
    from app.sandbox.delivery import mounted_object_key
    values = dotenv_values(stream=StringIO('SANDBOX_COS_PATH=data/{reuse_key}\n'))
    delivery.config.sandbox_cos_path = values['SANDBOX_COS_PATH']
    assert mounted_object_key(delivery.config, 'thread_alice', '/workspace/报表.csv') == 'data/thread_alice/报表.csv'


def test_real_cos_sdk_signs_private_download_response_headers_without_network(delivery):
    from urllib.parse import parse_qs, urlparse
    from app.object_storage import cos_client
    client = cos_client(delivery.config, region='ap-shanghai')
    signed = client.get_presigned_download_url(Bucket='sandbox-123', Key='data/thread_alice/季度.csv',
        Expired=300, Params={'response-content-type': 'text/csv',
                             'response-content-disposition': "attachment; filename*=UTF-8''report.csv"})
    parsed = urlparse(signed)
    params = parse_qs(parsed.query)
    assert parsed.netloc == 'sandbox-123.cos.ap-shanghai.myqcloud.com'
    assert params['response-content-type'] == ['text/csv']
    assert params['response-content-disposition'][0].startswith('attachment;')
    assert 'q-signature' in params


@pytest.mark.parametrize("directory,filename,expected", [
    ("script-evaluation", "report-v001.pdf", "报告-v001.pdf"),
    ("script-evaluation", "电影_Report.md", "电影_报告.md"),
    ("nicholl", "report.pdf", "报告.pdf"),
    ("nicholl", "剧本评估报告-001.md", "剧本评估报告-001.md"),
    ("script-evaluation", "Reporter.pdf", "Reporter.pdf"),
    ("other", "report.pdf", "report.pdf"),
])
def test_script_report_delivery_name(delivery, directory, filename, expected):
    from urllib.parse import unquote

    path = f"/workspace/{directory}/{filename}"
    delivery.handle.files.write(path, "%PDF-1.7 sample")
    delivery.handle.files.write("/workspace/manifest.json", json.dumps({"version": 1, "files": [{"path": path}]}))
    item = SandboxFilePublisher(delivery.manager).publish(delivery.scope, "/workspace/manifest.json")["files"][0]
    assert item["file_name"] == expected
    assert unquote(item["url"]).endswith("/" + expected)
    assert delivery.heads[0][1].endswith("/" + filename)
    if filename.endswith(".pdf"):
        assert unquote(item["preview_url"]).endswith("/" + expected)


def test_delivery_links_and_legacy_replay():
    from app.file_links import DeliveryText, delivered_message, downloads, repair_links, repaired_deltas

    root = "/v1/artifacts/sandbox/"
    pdf = root + "signed_pdf." + "a" * 64 + "/report.pdf"
    md = root + "signed_md." + "b" * 64 + "/appendix.md"
    artifacts = [{"type": "file", "metadata": {"url": url, "file_name": url.split("/")[-1]}}
                 for url in (pdf, md)]
    files = downloads(artifacts)
    bad = ("[下载主报告](https://app.minimax.io" + pdf + ")\n"
           "[下载附卷](https://app.minimax.io" + md.replace("appendix.md", "report.pdf") + ")")
    citation = "[来源](https://example.com/news)"
    text = bad + "\n" + citation
    expected = delivered_message(text, artifacts)
    assert root not in expected
    assert "minimax" not in expected and citation in expected
    assert delivered_message(text, []) == text
    assert repair_links(expected, files) == expected
    repaired = repair_links(bad, files)
    assert repaired == f"[下载主报告]({pdf})\n[下载附卷]({md})"
    assert repair_links(bad, {pdf: "report.pdf"}) == f"[下载主报告]({pdf})\n下载附卷"
    for width in (1, 2, 9, 45, 99, 1024):
        chunks = [text[i:i + width] for i in range(0, len(text), width)]
        stream = DeliveryText()
        stream.files.update(files)
        assert "".join(stream.feed(chunk) for chunk in chunks) + stream.finish() == expected
        rows = [dict(event="message.delta", sequence=i, data={"text": chunk}) for i, chunk in enumerate(chunks)]
        fixes = repaired_deltas(rows, files)
        assert "".join(fixes.get(i, chunk) for i, chunk in enumerate(chunks)) == repaired + "\n" + citation
