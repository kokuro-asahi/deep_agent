import asyncio
from contextlib import contextmanager
from io import BytesIO
import json
import logging
from types import SimpleNamespace
from zipfile import ZipFile, ZipInfo

import httpx
import pytest

from app import document_parsing as parsing
from app.errors import AppError, ErrorCode
from app.model_messages import to_model_message
from app.sandbox.delivery import mounted_object_key


SCOPE = dict(user_id="alice", thread_id="thread_owned", run_id="run_test")
PDF = dict(type="file", file_name="材料.pdf", mime_type="application/pdf", sha256="a" * 64,
           object_key="data/thread_owned/uploads/source.pdf", attachment_id="att_source",
           path="/workspace/uploads/source.pdf", url="/v1/threads/thread_owned/files/content?path=source")


class Missing(Exception):
    def get_status_code(self):
        return 404


def zip_bytes(files):
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for name, data in files:
            archive.writestr(name, data)
    return output.getvalue()


@pytest.fixture
def parser(monkeypatch):
    settings = SimpleNamespace(pdf_parsing_enabled=True, pdf_parsing_secret_id="test-id",
        pdf_parsing_secret_key="test-secret", pdf_parsing_region="ap-guangzhou",
        pdf_parsing_timeout_seconds=10, pdf_parsing_poll_seconds=1,
        cos_bucket="frontend-123", cos_region="ap-shanghai", cos_secret_id="unit-only",
        cos_secret_key="unit-only", sandbox_cos_bucket="sandbox-123", sandbox_cos_region="ap-shanghai",
        sandbox_cos_path="data/{reuse_key}", sandbox_user="user")
    state = SimpleNamespace(settings=settings, objects={}, api=[], writes=[], heads=[], acls=[],
        source_signs=[], visible=True, sleeps=[], downloads=0, query_results=[], submit_result=None,
        archive=zip_bytes([("result/doc.md", "# 标题\n\n|数值|\n|---|\n|42|\n![](images/a.png)"),
                           ("result/doc.json", '{"pages":[{"page":1}]}'), ("result/images/a.png", b"image")]))

    def put_object(**kwargs):
        data = kwargs["Body"]
        state.objects[kwargs["Key"]] = data.read() if hasattr(data, "read") else data
        assert kwargs["ACL"] == "private"

    def get_object(Bucket, Key):
        if Key not in state.objects:
            raise Missing()
        stream = BytesIO(state.objects[Key])
        return {"Body": SimpleNamespace(get_stream=lambda **kw: iter([stream.read()]), get_raw_stream=lambda: stream)}

    def head_object(Bucket, Key):
        state.heads.append(Key)
        if Key not in state.objects:
            raise Missing()
        return {"Content-Length": str(len(state.objects[Key]))}

    def presign(**kwargs):
        state.source_signs.append(kwargs)
        return "https://sandbox-123.cos.ap-shanghai.myqcloud.com/owned.pdf?q-signature=SOURCE_SECRET"

    state.client = SimpleNamespace(put_object=put_object, get_object=get_object, head_object=head_object,
        put_object_acl=lambda **kw: state.acls.append(kw), get_presigned_download_url=presign)
    monkeypatch.setattr(parsing, "cos_client", lambda *a, **kw: state.client)

    def write(path, data, **kwargs):
        state.writes.append(path)
        state.objects[mounted_object_key(settings, "thread_owned", path)] = data.read()
        state.visible = True

    @contextmanager
    def operation(scope, skill_files):
        assert scope == SCOPE
        yield SimpleNamespace(files=SimpleNamespace(write=write))

    state.manager = SimpleNamespace(store=SimpleNamespace(get=lambda *a: None), operation=operation,
        provider=SimpleNamespace(flush=lambda *a: None, run=lambda *a, **kw:
            SimpleNamespace(exit_code=0, stdout="True\n" if state.visible else "False\n")))

    def serve(request):
        if request.method == "GET":
            state.downloads += 1
            return httpx.Response(200, content=state.archive)
        params = json.loads(request.content)
        action = request.headers["X-TC-Action"]
        state.api.append((action, params, dict(request.headers)))
        if action == "SubmitMultimodalDocParseJob":
            result = state.submit_result or {"TaskId": "task-123"}
        elif state.query_results:
            result = state.query_results.pop(0)
        else:
            result = {"Status": "Success", "SuccessPageNum": 2, "FailPageNum": 0,
                      "ResultUrl": "https://results-123.cos.ap-guangzhou.myqcloud.com/result.zip?q-signature=RESULT_SECRET"}
        return httpx.Response(200, json={"Response": result})

    real_client = httpx.Client
    monkeypatch.setattr(parsing.httpx, "Client", lambda **kwargs:
                        real_client(transport=httpx.MockTransport(serve), **kwargs))
    monkeypatch.setattr(parsing.time, "sleep", lambda seconds: state.sleeps.append(seconds))
    return state


def run(state, content=None):
    return parsing.parse_pdf_attachments(state.settings, state.manager, SCOPE, content or [PDF])


def job(state):
    return json.loads(next(value for key, value in state.objects.items() if key.startswith("pdf-parser-jobs/")))


def test_async_parse_uses_owned_source_and_publishes_private_outputs_before_model(parser, caplog):
    caplog.set_level(logging.DEBUG, logger="httpx")
    block = run(parser)[0]
    assert parser.source_signs[0]["Key"] == PDF["object_key"]
    action, params, headers = parser.api[0]
    assert action == "SubmitMultimodalDocParseJob"
    assert params["FileType"] == 1 and params["ResultType"] == 9 and params["EnableSubImg"] is True
    assert headers["authorization"].startswith("TC3-HMAC-SHA256 Credential=test-id/")
    assert headers["x-tc-version"] == "2018-11-19"
    parsed = block["parsed_document"]
    assert parsed["status"] == "ready"
    assert len(parsed["markdown_paths"]) == len(parsed["json_paths"]) == 1
    assert "42" in parser.objects[mounted_object_key(parser.settings, "thread_owned", parsed["markdown_paths"][0])].decode()
    assert len(parser.acls) == 4
    message = str(to_model_message("user", [block]))
    assert parsed["markdown_paths"][0] in message
    assert PDF["path"] not in message and "image_url" not in message
    assert "SOURCE_SECRET" not in str(job(parser)) + caplog.text + message
    assert "RESULT_SECRET" not in str(job(parser)) + caplog.text + message
    assert "test-secret" not in str(job(parser)) + caplog.text + message


def test_identical_pdf_reuses_cache_even_with_a_different_filename(parser):
    first = run(parser)[0]
    second = run(parser, [{**PDF, "file_name": "renamed.pdf"}])[0]
    assert first["parsed_document"] == second["parsed_document"]
    assert [a for a, _, _ in parser.api].count("SubmitMultimodalDocParseJob") == 1
    assert parser.downloads == 1


def test_cached_outputs_repair_negative_mount_cache_without_provider_call(parser):
    run(parser)
    calls = len(parser.api)
    parser.visible = False
    run(parser)
    assert len(parser.api) == calls
    assert len(parser.writes) == 8


def test_deleted_cached_output_is_restored_from_existing_provider_task(parser):
    block = run(parser)[0]
    key = mounted_object_key(parser.settings, "thread_owned", block["parsed_document"]["markdown_paths"][0])
    del parser.objects[key]
    parser.visible = False
    run(parser)
    assert key in parser.objects
    assert [a for a, _, _ in parser.api].count("SubmitMultimodalDocParseJob") == 1
    assert parser.downloads == 2


def test_empty_markdown_is_not_reported_as_ready(parser):
    parser.archive = zip_bytes([("doc.md", " \n"), ("doc.json", "{}")])
    with pytest.raises(AppError, match="没有可读取的正文"):
        run(parser)
    assert job(parser)["status"] != "ready"


def test_failed_document_message_does_not_expose_original_pdf_to_model():
    block = {**PDF, "parsed_document": {"status": "failed"}}
    message = str(to_model_message("user", [block]))
    assert PDF["path"] not in message and PDF["url"] not in message
    assert "没有可用正文" in message


def test_timeout_retains_task_and_next_attempt_resumes_without_new_submission(parser, monkeypatch):
    clock = iter([0, 11])
    monkeypatch.setattr(parsing.time, "monotonic", lambda: next(clock))
    parser.query_results = [{"Status": "Processing"}]
    with pytest.raises(AppError, match="超时"):
        run(parser)
    assert job(parser)["task_id"] == "task-123"
    monkeypatch.setattr(parsing.time, "monotonic", lambda: 0)
    run(parser)
    assert [a for a, _, _ in parser.api].count("SubmitMultimodalDocParseJob") == 1


def test_partial_page_failures_are_preserved_and_warn_model(parser):
    parser.query_results = [{"Status": "Success", "SuccessPageNum": 1, "FailPageNum": 1,
        "FailedPages": [{"PageNumber": 2}],
        "ResultUrl": "https://results-123.cos.ap-guangzhou.myqcloud.com/result.zip"}]
    block = run(parser)[0]
    assert block["parsed_document"]["failed_pages"] == [{"PageNumber": 2}]
    assert "不要声称已经读完全文" in str(to_model_message("user", [block]))


def test_provider_failure_is_explicit_and_never_echoes_error_urls(parser):
    parser.query_results = [{"Status": "Failed", "ErrorMessage": "https://secret.example/?token=PRIVATE"}]
    with pytest.raises(AppError) as caught:
        run(parser)
    assert caught.value.code == ErrorCode.DOCUMENT_PARSE_FAILED
    assert "PRIVATE" not in str(caught.value)
    assert job(parser)["status"] == "failed" and not parser.writes


@pytest.mark.parametrize("code, expected", [
    ("AuthFailure.UnauthorizedOperation", "ocr:SubmitMultimodalDocParseJob"),
    ("FailedOperation.UnOpenError", "控制台开通"),
])
def test_provider_setup_errors_explain_required_action_without_leaking_details(parser, code, expected):
    parser.submit_result = {"Error": {"Code": code, "Message": "https://private.example/?token=PROVIDER_TOKEN_VALUE"}}
    with pytest.raises(AppError) as caught:
        run(parser)
    assert expected in str(caught.value)
    assert "PROVIDER_TOKEN_VALUE" not in str(caught.value)
    assert caught.value.retryable is False
    assert job(parser)["status"] == "failed"
    assert "task_id" not in job(parser)
    assert not parser.writes


def test_broken_download_requeries_existing_task_on_retry(parser):
    original = parser.archive
    parser.archive = b"broken archive"
    with pytest.raises(AppError, match="损坏"):
        run(parser)
    parser.archive = original
    run(parser)
    assert [a for a, _, _ in parser.api].count("SubmitMultimodalDocParseJob") == 1


@pytest.mark.parametrize("path", ["../escape.md", "/workspace/escape.md", "a/../../escape.md", "a\\evil.md"])
def test_archive_paths_rejected_before_any_sandbox_write(parser, path):
    parser.archive = zip_bytes([("doc.md", "safe"), (path, "escape")])
    with pytest.raises(AppError, match="路径"):
        run(parser)
    assert not parser.writes


def test_symlinks_and_expanded_size_limits_are_rejected(parser, monkeypatch):
    info = ZipInfo("doc.md")
    info.external_attr = (0o120777 << 16)
    parser.archive = zip_bytes([(info, "target")])
    with pytest.raises(AppError, match="路径"):
        run(parser)
    parser.archive = zip_bytes([("doc.md", "too large")])
    monkeypatch.setattr(parsing, "MAX_OUTPUT_BYTES", 1)
    with pytest.raises(AppError, match="大小"):
        run(parser)
    assert not parser.writes


@pytest.mark.parametrize("url", ["http://results-123.cos.ap-guangzhou.myqcloud.com/x", "https://127.0.0.1/x",
                                     "https://evil.example/x", "https://a-123.cos.ap-guangzhou.myqcloud.com.evil/x"])
def test_result_urls_are_restricted_to_https_cos(parser, url):
    parser.query_results = [{"Status": "Success", "ResultUrl": url}]
    with pytest.raises(AppError, match="地址"):
        run(parser)
    assert parser.downloads == 0


def test_unknown_submission_is_not_automatically_repeated(parser, monkeypatch):
    original = parsing.TencentDocumentClient.call

    def call(self, action, params):
        if action == "SubmitMultimodalDocParseJob":
            raise httpx.ReadTimeout("sensitive-source-url")
        return original(self, action, params)

    monkeypatch.setattr(parsing.TencentDocumentClient, "call", call)
    with pytest.raises(AppError) as caught:
        run(parser)
    assert "sensitive-source-url" not in str(caught.value)
    with pytest.raises(AppError, match="提交结果未知"):
        run(parser)
    assert len(parser.source_signs) == 1


def test_non_pdf_and_disabled_parser_preserve_existing_behavior(parser):
    txt = {**PDF, "file_name": "notes.txt", "mime_type": "text/plain"}
    assert run(parser, [txt]) == [txt]
    parser.settings.pdf_parsing_enabled = False
    assert run(parser) == [PDF]
    assert not parser.api and not parser.objects


@pytest.mark.parametrize("failure", [False, True])
def test_prepare_documents_persists_status_and_never_dispatches_raw_pdf(parser, monkeypatch, failure):
    import app.services as services
    from app.schemas import RunRequest

    saved = []
    async def db_event(name, operation, *args, **kwargs):
        saved.append(args[5])

    monkeypatch.setattr(services, "get_settings", lambda: parser.settings)
    monkeypatch.setattr(services, "_db_event", db_event)
    monkeypatch.setattr(services.runtime, "get_sandbox_manager", lambda: parser.manager)
    monkeypatch.setattr("app.sandbox.backend.selected_skills_backend", lambda *a: (None, ()))
    service = object.__new__(services.RunService)
    service._run_guard = SimpleNamespace(run_id="run_test", scope=SCOPE)
    request = RunRequest(user_id="alice", thread_id="thread_owned", content=[dict(type="text", text="分析 PDF")])
    if failure:
        parser.query_results = [{"Status": "Failed"}]
        with pytest.raises(AppError):
            asyncio.run(service.prepare_documents([PDF], request, "thread_owned", 1, []))
        assert saved[-1][0]["parsed_document"]["status"] == "failed"
    else:
        content = asyncio.run(service.prepare_documents([PDF], request, "thread_owned", 1, []))
        assert saved[-1] == content
        assert saved[-1][0]["parsed_document"]["status"] == "ready"
        assert PDF["path"] not in str(to_model_message("user", content))
    assert saved[0][0]["parsed_document"]["status"] == "processing"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", [False, True])
def test_run_waits_for_parsing_and_does_not_call_model_on_failure(parser, monkeypatch, stream, failure):
    import app.services as services
    from app.schemas import RunRequest

    models, saved = [], []
    service = object.__new__(services.RunService)
    service._run_guard = SimpleNamespace(run_id="run_test", scope=SCOPE,
        thread=dict(thread_id="thread_owned", context_version=1))
    service._stream_initial = None

    async def noop(*args):
        pass

    async def db_event(name, operation, *args, **kwargs):
        if name == "next_sequence":
            return 1
        if name == "save_user_message":
            saved.append(args[5])

    async def allow(*args):
        return {"blocked": False}

    async def invoke(messages, *args):
        models.append(messages)
        assert job(parser)["status"] == "ready"
        return {"message": "解析完成", "usage": {}}

    async def events(messages, *args):
        await invoke(messages)
        yield {"type": "text", "text": "解析完成"}

    parser.settings.attachment_source_hosts = ()
    for name in ("prepare_run", "finish_run", "sync_sandbox"):
        monkeypatch.setattr(service, name, noop)
    monkeypatch.setattr(services, "get_settings", lambda: parser.settings)
    monkeypatch.setattr(services, "_db_event", db_event)
    monkeypatch.setattr(services, "_attach_request_context", noop)
    monkeypatch.setattr(services, "log_agent_event", lambda **kw: None)
    monkeypatch.setattr(services, "import_attachments", lambda *a: [PDF])
    monkeypatch.setattr(services.runtime, "get_sandbox_manager", lambda: parser.manager)
    monkeypatch.setattr("app.sandbox.backend.selected_skills_backend", lambda *a: (None, ()))
    service.model_guard = SimpleNamespace(check=allow)
    service.agent = SimpleNamespace(ainvoke=invoke, astream_events=events)
    if failure:
        parser.query_results = [{"Status": "Failed"}]
    request = RunRequest(user_id="alice", thread_id="thread_owned", stream=stream,
        content=[dict(type="file", file_name="材料.pdf", url="https://frontend.example/file.pdf")])

    async def collect():
        if stream:
            emitted = [event async for event in service.run_stream(request)]
            names = [name for name, _ in emitted]
            assert names[:3] == ["run.started", "attachments.imported", "attachments.parsing"]
            assert names[-1] == ("run.failed" if failure else "run.completed")
            assert ("attachments.parse_failed" if failure else "attachments.parsed") in names
        else:
            result = await service.run_json(request)
            assert result.status == ("failed" if failure else "completed")

    asyncio.run(collect())
    assert len(models) == (0 if failure else 1)
    assert saved[-1][0]["parsed_document"]["status"] == ("failed" if failure else "ready")
    if models:
        assert PDF["path"] not in str(models)
