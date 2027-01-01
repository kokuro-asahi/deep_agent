import asyncio
from contextlib import contextmanager
import hashlib
from io import BytesIO
import json
import mimetypes
from pathlib import Path
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from app import document_parsing as parsing
from app.errors import AppError, ErrorCode
from app.model_messages import to_model_message
from app.sandbox.delivery import mounted_object_key
from scripts.check_pdf_flow import make_pdf, make_docx


SCOPE = dict(user_id="alice", thread_id="thread_owned", run_id="run_test")
PDF = dict(type="file", file_name="材料.pdf", mime_type="application/pdf", sha256="a" * 64,
           object_key="data/thread_owned/uploads/source.pdf", attachment_id="att_source",
           path="/workspace/uploads/source.pdf", url="/v1/threads/thread_owned/files/content?path=source")


class Missing(Exception):
    def get_status_code(self):
        return 404


@pytest.fixture
def parser(monkeypatch, tmp_path):
    pytest.importorskip("pypdf", reason="PDF extraction tests require the sandbox's pypdf dependency")
    settings = SimpleNamespace(pdf_parsing_enabled=True, pdf_parsing_timeout_seconds=10,
        attachment_max_bytes=50 * 1024 * 1024,
        cos_bucket="frontend-123", cos_region="ap-shanghai", cos_secret_id="unit-only",
        cos_secret_key="unit-only", sandbox_cos_bucket="sandbox-123", sandbox_cos_region="ap-shanghai",
        sandbox_cos_path="data/{reuse_key}", sandbox_user="user")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    state = SimpleNamespace(settings=settings, objects={}, commands=[], acls=[], extracts=0,
                            workspace=workspace, error=None, result=None, script_replace=None, flush_error=False)

    def set_pdf(data, name="材料.pdf"):
        sha = hashlib.sha256(data).hexdigest()
        state.pdf = {**PDF, "sha256": sha, "file_name": name, "path": f"/workspace/uploads/{sha}/{name}",
                     "mime_type": mimetypes.guess_type(name)[0] or "application/octet-stream"}
        source = workspace / Path(state.pdf["path"]).relative_to("/workspace")
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)

    state.set_pdf = set_pdf
    set_pdf(make_pdf("LOCALCHECK123"))

    def put_object(**kwargs):
        state.objects[kwargs["Key"]] = kwargs["Body"]
        assert kwargs["ACL"] == "private"

    def get_object(Bucket, Key):
        if Key not in state.objects:
            raise Missing()
        stream = BytesIO(state.objects[Key])
        return {"Body": SimpleNamespace(get_stream=lambda **kw: iter([stream.read()]), get_raw_stream=lambda: stream)}

    def head_object(Bucket, Key):
        if Key not in state.objects:
            raise Missing()
        return {"Content-Length": str(len(state.objects[Key]))}

    state.client = SimpleNamespace(put_object=put_object, get_object=get_object, head_object=head_object,
                                  put_object_acl=lambda **kw: state.acls.append(kw))
    monkeypatch.setattr(parsing, "cos_client", lambda *a, **kw: state.client)

    @contextmanager
    def operation(scope, skill_files):
        yield SimpleNamespace()

    def flush(sandbox):
        if state.flush_error:
            raise RuntimeError("PRIVATE_SYNC_ERROR")
        for path in workspace.rglob("*"):
            if path.is_file():
                key = mounted_object_key(settings, "thread_owned", "/workspace/" + str(path.relative_to(workspace)))
                state.objects[key] = path.read_bytes()

    def execute(sandbox, command, **kwargs):
        state.commands.append((command, kwargs))
        is_extraction = "class ExtractionError" in command
        if is_extraction:
            state.extracts += 1
            if state.result:
                return state.result
            if state.error:
                return SimpleNamespace(exit_code=1, stdout=json.dumps(dict(status="failed", error=state.error)))
        # Run the real sandbox program in a subprocess, mapping its mount into
        # the test's temporary directory. No PDF parser or extraction is mocked.
        args = shlex.split(command)
        assert args[:2] == ["python3", "-c"]
        args[0] = sys.executable
        args = [arg.replace("/workspace", str(workspace)) for arg in args]
        if is_extraction and state.script_replace:
            args[2] = args[2].replace(*state.script_replace)
        result = subprocess.run(args, capture_output=True, text=True, timeout=kwargs["timeout"], cwd=tmp_path)
        return SimpleNamespace(exit_code=result.returncode, stdout=result.stdout, stderr=result.stderr)

    state.manager = SimpleNamespace(store=SimpleNamespace(get=lambda *a: None), operation=operation,
                                   provider=SimpleNamespace(flush=flush, run=execute))
    return state


def run(state, content=None, scope=None):
    return parsing.parse_document_attachments(state.settings, state.manager, scope or SCOPE,
                                         [state.pdf] if content is None else content)


def cache(state):
    return json.loads(next(value for key, value in state.objects.items()
                           if key.startswith(("pdf-text-cache/", "document-text-cache/"))))


def local_path(state, path):
    return state.workspace / Path(path).relative_to("/workspace")


def multi_page_pdf(*kinds):
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, NumberObject, DecodedStreamObject

    writer = PdfWriter()
    for kind in kinds:
        if kind == "text":
            writer.add_page(PdfReader(BytesIO(make_pdf("LOCALCHECK123"))).pages[0])
        else:
            page = writer.add_blank_page(width=595, height=842)
            if kind == "image":
                image = DecodedStreamObject()
                image.set_data(b"\x00\x00\x00")
                for key, value in {"/Type": NameObject("/XObject"), "/Subtype": NameObject("/Image"),
                    "/Width": NumberObject(1), "/Height": NumberObject(1),
                    "/ColorSpace": NameObject("/DeviceRGB"), "/BitsPerComponent": NumberObject(8)}.items():
                    image[NameObject(key)] = value
                page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"):
                    DictionaryObject({NameObject("/Im0"): writer._add_object(image)})})
                drawing = DecodedStreamObject()
                drawing.set_data(b"q 200 0 0 200 50 50 cm /Im0 Do Q")
                page[NameObject("/Contents")] = writer._add_object(drawing)
    out = BytesIO()
    writer.write(out)
    return out.getvalue()


def test_text_extracted_in_sandbox_with_private_outputs_before_model(parser):
    block = run(parser)[0]
    parsed = block["parsed_document"]
    assert parsed["status"] == "ready" and parsed["parser"] == "pdf-text-v1"
    assert parsed["success_pages"] == parsed["total_pages"] == 1
    assert parsed["failed_page_count"] == 0
    text = local_path(parser, parsed["markdown_paths"][0]).read_text()
    assert "LOCALCHECK123" in text and "32000" in text and "第 1 页" in text
    pages = json.loads(local_path(parser, parsed["json_paths"][0]).read_text())
    assert pages["pages"][0]["page"] == 1 and "32000" in pages["pages"][0]["text"]
    assert len(parser.acls) == 4 and all(acl["ACL"] == "private" for acl in parser.acls)
    assert cache(parser)["status"] == "ready"
    message = str(to_model_message("user", [block]))
    assert "/workspace/inputs/01/document.md" in message and "/workspace/parsed/" not in message
    assert local_path(parser, parsed["input_dir"] + "/document.md").read_text() == text
    assert parser.pdf["path"] not in message and "LOCALCHECK123" not in message
    assert "不包含图片" in message
    assert parser.extracts == 1
    assert parser.commands[0][1]["timeout"] == parser.settings.pdf_parsing_timeout_seconds


def test_identical_pdf_reuses_cache_even_with_a_different_filename(parser):
    first = run(parser)[0]
    second = run(parser, [{**parser.pdf, "file_name": "renamed.pdf"}])[0]
    assert first["parsed_document"] == second["parsed_document"]
    assert parser.extracts == 1


@pytest.mark.parametrize("damage", ["deleted", "modified"])
def test_missing_or_modified_cache_is_reextracted(parser, damage):
    block = run(parser)[0]
    path = local_path(parser, block["parsed_document"]["markdown_paths"][0])
    if damage == "deleted":
        path.unlink()
    else:
        path.write_bytes(b"x" * path.stat().st_size)
    run(parser)
    assert parser.extracts == 2 and "LOCALCHECK123" in path.read_text()


def test_cache_is_scoped_by_user_and_session(parser):
    parser.manager.store.get = lambda *a: {"storage_key": "thread_owned"}
    run(parser)
    run(parser, scope={**SCOPE, "user_id": "bob"})
    run(parser, scope={**SCOPE, "thread_id": "another_thread"})
    assert len([key for key in parser.objects if key.startswith("pdf-text-cache/")]) == 3
    assert parser.extracts == 3


def test_chinese_text_layer_is_preserved(parser):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject, ArrayObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    cmap = DecodedStreamObject()
    cmap.set_data(b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def "
        b"/CMapName /Test def /CMapType 2 def "
        b"1 begincodespacerange <0000> <FFFF> endcodespacerange "
        b"4 beginbfchar <0001> <4E2D> <0002> <6587> <0003> <6D4B> <0004> <8BD5> endbfchar "
        b"endcmap CMapName currentdict /CMap defineresource pop end end")
    descendant = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/CIDFontType2"), NameObject("/BaseFont"): NameObject("/Test")})
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"), NameObject("/BaseFont"): NameObject("/Test"),
        NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([writer._add_object(descendant)]),
        NameObject("/ToUnicode"): writer._add_object(cmap)})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"):
        DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    drawing = DecodedStreamObject()
    drawing.set_data(b"BT /F1 18 Tf 50 780 Td <0001000200030004> Tj ET")
    page[NameObject("/Contents")] = writer._add_object(drawing)
    out = BytesIO()
    writer.write(out)
    parser.set_pdf(out.getvalue())
    block = run(parser)[0]
    assert "中文测试" in local_path(parser, block["parsed_document"]["markdown_paths"][0]).read_text()


@pytest.mark.parametrize("kind", ["image", "blank"])
def test_pdf_without_text_is_rejected_without_ready_cache(parser, kind):
    parser.set_pdf(multi_page_pdf(kind))
    with pytest.raises(AppError, match="没有可提取的文字") as caught:
        run(parser)
    assert caught.value.code == ErrorCode.DOCUMENT_PARSE_FAILED
    assert not any(key.startswith("pdf-text-cache/") for key in parser.objects)


def test_mixed_pages_preserve_original_page_numbers_and_mark_missing_text(parser):
    parser.set_pdf(multi_page_pdf("image", "text", "blank", "text"))
    block = run(parser)[0]
    parsed = block["parsed_document"]
    assert parsed["total_pages"] == 4 and parsed["success_pages"] == 2
    assert parsed["failed_pages"] == [{"PageNumber": 1, "reason": "no_text"}, {"PageNumber": 3, "reason": "no_text"}]
    pages = json.loads(local_path(parser, parsed["json_paths"][0]).read_text())["pages"]
    assert [p["page"] for p in pages] == [1, 2, 3, 4]
    assert pages[0]["text"] == "" and "LOCALCHECK123" in pages[1]["text"]
    assert "不要声称已经读完全文" in str(to_model_message("user", [block]))
    assert sorted(p.name for p in local_path(parser, parsed["resource_dir"]).iterdir()) == ["document.md", "pages.json"]


def test_encrypted_pdf_is_rejected(parser):
    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    writer.append(PdfReader(BytesIO(make_pdf("SECRET"))))
    writer.encrypt("password")
    out = BytesIO()
    writer.write(out)
    parser.set_pdf(out.getvalue())
    with pytest.raises(AppError, match="加密"):
        run(parser)


def test_corrupt_pdf_and_changed_source_are_rejected(parser):
    parser.set_pdf(b"not a valid PDF PRIVATE_SOURCE_TEXT")
    with pytest.raises(AppError, match="损坏") as caught:
        run(parser)
    assert "PRIVATE_SOURCE_TEXT" not in str(caught.value)
    local_path(parser, parser.pdf["path"]).write_bytes(b"changed")
    with pytest.raises(AppError, match="不一致"):
        run(parser)


@pytest.mark.parametrize("limit", ["input", "pages", "text"])
def test_extraction_limits_are_enforced(parser, limit):
    parser.set_pdf(multi_page_pdf("text", "text"))
    if limit == "input":
        parser.settings.attachment_max_bytes = 1
    elif limit == "pages":
        parser.script_replace = ("MAX_PAGES = 5000", "MAX_PAGES = 1")
    else:
        parser.script_replace = ("MAX_TEXT_BYTES = 32 * 1024 * 1024", "MAX_TEXT_BYTES = 1")
    with pytest.raises(AppError, match="超过处理限制"):
        run(parser)
    assert not any(key.startswith("pdf-text-cache/") for key in parser.objects)


def test_filename_is_passed_as_data_without_shell_expansion(parser):
    parser.set_pdf(make_pdf("SAFEFILENAME"), "报告 ' $(touch injected).pdf")
    block = run(parser)[0]
    assert "SAFEFILENAME" in local_path(parser, block["parsed_document"]["markdown_paths"][0]).read_text()
    assert not (parser.workspace.parent / "injected").exists()


@pytest.mark.parametrize("exit_code, stdout, expected", [
    (124, "PRIVATE_TIMEOUT_TEXT", "超时"),
    (137, "PRIVATE_LIMIT_TEXT", "资源限制"),
    (1, "PRIVATE_TRACEBACK_TEXT", "未完成"),
    (1, '{"status":"failed","error":"dependency_missing"}', "预装 pypdf"),
    (1, '{"status":"failed","error":"PRIVATE_UNKNOWN_TEXT"}', "文字提取失败"),
])
def test_sandbox_failures_are_safe_and_explicit(parser, exit_code, stdout, expected):
    parser.result = SimpleNamespace(exit_code=exit_code, stdout=stdout)
    with pytest.raises(AppError, match=expected) as caught:
        run(parser)
    assert "PRIVATE_" not in str(caught.value)
    assert not any(key.startswith("pdf-text-cache/") for key in parser.objects)


def test_failed_sync_never_commits_ready_cache_and_retry_can_succeed(parser):
    parser.flush_error = True
    with pytest.raises(AppError):
        run(parser)
    assert not any(key.startswith("pdf-text-cache/") for key in parser.objects)
    parser.flush_error = False
    assert run(parser)[0]["parsed_document"]["status"] == "ready"


def test_non_pdf_and_disabled_parser_preserve_existing_behavior(parser):
    txt = {**parser.pdf, "file_name": "notes.txt", "mime_type": "text/plain"}
    assert run(parser, [txt]) == [txt]
    parser.settings.pdf_parsing_enabled = False
    assert run(parser) == [parser.pdf]
    assert not parser.commands and not parser.objects


def test_failed_document_message_does_not_expose_original_pdf_to_model():
    block = {**PDF, "parsed_document": {"status": "failed"}}
    message = str(to_model_message("user", [block]))
    assert PDF["path"] not in message and PDF["url"] not in message
    assert "没有可用正文" in message


@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("kind", ["pdf", "docx"])
def test_prepare_documents_persists_status_and_never_dispatches_raw_pdf(parser, monkeypatch, failure, kind):
    if kind == "docx":
        parser.set_pdf(make_docx("WORDCHECK"), "材料.docx")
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
        parser.error = "no_text"
        with pytest.raises(AppError):
            asyncio.run(service.prepare_documents([parser.pdf], request, "thread_owned", 1, []))
        assert saved[-1][0]["parsed_document"]["status"] == "failed"
    else:
        content = asyncio.run(service.prepare_documents([parser.pdf], request, "thread_owned", 1, []))
        assert saved[-1] == content
        assert saved[-1][0]["parsed_document"]["status"] == "ready"
        assert parser.pdf["path"] not in str(to_model_message("user", content))
    assert saved[0][0]["parsed_document"]["status"] == "processing"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("failure", [False, True])
@pytest.mark.parametrize("kind", ["pdf", "docx", "xlsx"])
def test_run_waits_for_parsing_and_does_not_call_model_on_failure(parser, monkeypatch, stream, failure, kind):
    if kind == "docx":
        parser.set_pdf(make_docx("WORDCHECK"), "材料.docx")
    import app.services as services
    from app.schemas import RunRequest

    if kind == "xlsx":
        book = pytest.importorskip("openpyxl").Workbook()
        book.active["A1"] = "销售"
        data = BytesIO()
        book.save(data)
        parser.set_pdf(data.getvalue(), "销售.xlsx")
    models, saved = [], []
    service = object.__new__(services.RunService)
    service._run_guard = SimpleNamespace(run_id="run_test", scope=SCOPE,
        thread=dict(thread_id="thread_owned", context_version=1))
    service._stream_initial = None

    async def noop(*args):
        pass

    async def db_event(name, operation, *args, **kwargs):
        if name == "fail_run":
            return dict(code=args[1], message=args[2], retryable=args[3])
        if name == "next_sequence":
            return 1
        if name == "save_user_message":
            saved.append(args[5])

    async def allow(*args):
        return {"blocked": False}

    async def invoke(messages, *args):
        models.append(messages)
        assert cache(parser)["status"] == "ready"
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
    monkeypatch.setattr(services, "import_attachments", lambda *a: [parser.pdf])
    monkeypatch.setattr(services.runtime, "get_sandbox_manager", lambda: parser.manager)
    monkeypatch.setattr("app.sandbox.backend.selected_skills_backend", lambda *a: (None, ()))
    service.model_guard = SimpleNamespace(check=allow)
    service.agent = SimpleNamespace(ainvoke=invoke, astream_events=events)
    if failure:
        parser.error = "no_text"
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
        assert parser.pdf["path"] not in str(models)


def test_docx_is_forced_through_program_and_preserves_table_order(parser):
    parser.set_pdf(make_docx("中文WORDCHECK"), "材料.docx")
    block = run(parser)[0]
    parsed = block["parsed_document"]
    assert parsed["format"] == "docx" and parsed["parser"] == "word-text-v2"
    assert "total_pages" not in parsed
    structure = json.loads(local_path(parser, parsed["json_paths"][0]).read_text())
    assert structure["page_numbers_available"] is False
    assert [b["type"] for b in structure["blocks"]] == ["paragraph", "paragraph", "table"]
    assert structure["blocks"][2]["rows"] == [["Budget", "32000 CNY"]]
    text = local_path(parser, parsed["markdown_paths"][0]).read_text()
    assert parsed["total_chars"] == len(text)
    assert parsed["estimated_tokens"] == (len(text.encode()) + 2) // 3
    assert "内容块" not in text and parsed["line_count"] == len(text.splitlines())
    assert text.index("WORD PARSING CHECK") < text.index("中文WORDCHECK") < text.index("32000 CNY")
    message = str(to_model_message("user", [block]))
    assert "分段读取" not in message and "内容块" not in message
    assert f"offset=0、limit={len(text.splitlines())}" in message
    assert "Word 结果不提供可靠页码" in message and "无需重新解析原始文件" in message
    assert parser.pdf["path"] not in message and "32000 CNY" not in message
    run(parser)
    assert parser.extracts == 1
    assert any(k.startswith("document-text-cache/") for k in parser.objects)


def test_mixed_word_pdf_and_other_files_preserve_order_and_separate_results(parser):
    pdf = parser.pdf
    parser.set_pdf(make_docx("MIXEDWORD"), "材料.docx")
    word = parser.pdf
    other = dict(type="file", file_name="notes.txt", mime_type="text/plain")
    result = run(parser, [pdf, other, word])
    assert result[0]["parsed_document"]["format"] == "pdf"
    assert result[1] == other
    assert result[2]["parsed_document"]["format"] == "docx"
    assert result[0]["parsed_document"]["resource_dir"] != result[2]["parsed_document"]["resource_dir"]
    assert parser.extracts == 2


def rewrite_docx(data, **parts):
    from zipfile import ZipFile
    out = BytesIO()
    with ZipFile(BytesIO(data)) as source, ZipFile(out, "w") as target:
        for name in source.namelist():
            target.writestr(name, parts.pop(name, source.read(name)))
        for name, value in parts.items():
            target.writestr(name, value)
    return out.getvalue()


def test_docx_preserves_headers_footnotes_tabs_breaks_and_ignores_deleted_text(parser):
    data = make_docx("WORDCHECK")
    from zipfile import ZipFile
    with ZipFile(BytesIO(data)) as archive:
        xml = archive.read("word/document.xml").decode().replace('<w:sectPr/>',
            '<w:p><w:r><w:t>前文</w:t><w:tab/><w:t>后文</w:t><w:br/><w:t>第二行</w:t></w:r>'
            '<w:del><w:r><w:t>DELETEDSECRET</w:t></w:r></w:del></w:p><w:sectPr/>')
    supplement = '<w:hdr xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>页眉</w:t></w:r></w:p></w:hdr>'
    parser.set_pdf(rewrite_docx(data, **{"word/document.xml": xml, "word/header1.xml": supplement}), "附录.docx")
    parsed = run(parser)[0]["parsed_document"]
    text = local_path(parser, parsed["markdown_paths"][0]).read_text()
    assert "前文\t后文\n第二行" in text and "页眉" in text and "DELETEDSECRET" not in text


def test_strict_ooxml_document_is_supported(parser):
    from zipfile import ZipFile
    data = make_docx("STRICTWORD")
    with ZipFile(BytesIO(data)) as archive:
        xml = archive.read("word/document.xml").replace(
            b"http://schemas.openxmlformats.org/wordprocessingml/2006/main", b"http://purl.oclc.org/ooxml/wordprocessingml/main")
    parser.set_pdf(rewrite_docx(data, **{"word/document.xml": xml}), "严格.docx")
    parsed = run(parser)[0]["parsed_document"]
    assert "STRICTWORD" in local_path(parser, parsed["markdown_paths"][0]).read_text()


@pytest.mark.parametrize("data, expected", [
    (b"PRIVATE_CORRUPT_WORD", "损坏或加密"),
    (rewrite_docx(make_docx("empty"), **{"word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body/></w:document>'}), "没有可提取的文字"),
    (rewrite_docx(make_docx("evil"), **{"word/document.xml": '<!DOCTYPE doc [<!ENTITY evil "PRIVATE_ENTITY">]><doc>&evil;</doc>'}), "损坏或加密"),
])
def test_invalid_empty_and_entity_docx_fail_without_model_fallback(parser, data, expected):
    parser.set_pdf(data, "无效.docx")
    with pytest.raises(AppError, match=expected) as caught:
        run(parser)
    assert "PRIVATE_" not in str(caught.value)
    assert not any(k.startswith("document-text-cache/") for k in parser.objects)


def test_word_zip_size_is_bounded(parser):
    parser.set_pdf(make_docx("LIMITCHECK"), "过大.docx")
    parser.script_replace = ("MAX_ZIP_BYTES = 128 * 1024 * 1024", "MAX_ZIP_BYTES = 1")
    with pytest.raises(AppError, match="超过处理限制"):
        run(parser)


def test_legacy_doc_missing_office_is_explicit(parser):
    parser.settings.document_parsing_office_command = "nonexistent-word-converter"
    parser.set_pdf(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1test", "旧版.doc")
    with pytest.raises(AppError, match="LibreOffice Writer"):
        run(parser)


def test_legacy_doc_conversion_and_text_extraction(parser, tmp_path):
    import shutil
    office = shutil.which("libreoffice")
    if not office:
        pytest.skip("Legacy Word integration requires LibreOffice Writer")
    source = tmp_path / "legacy-source.docx"
    source.write_bytes(make_docx("LEGACYWORDCHECK"))
    profile = (tmp_path / "fixture-profile").as_uri()
    converted = subprocess.run([office, "-env:UserInstallation=" + profile, "--headless", "--convert-to",
        "doc:MS Word 97", "--outdir", str(tmp_path), str(source)], capture_output=True, text=True, timeout=45)
    doc = tmp_path / "legacy-source.doc"
    if converted.returncode or not doc.is_file():
        pytest.fail("LibreOffice Writer could not generate the legacy Word test fixture")
    parser.set_pdf(doc.read_bytes(), "旧版.doc")
    parsed = run(parser)[0]["parsed_document"]
    assert parsed["format"] == "doc" and "total_pages" not in parsed
    text = local_path(parser, parsed["markdown_paths"][0]).read_text()
    assert "LEGACYWORDCHECK" in text and "32000" in text


@pytest.mark.parametrize("kind", ["xlsx", "xls"])
def test_excel_workbook(parser, kind):
    data = BytesIO()
    if kind == "xlsx":
        book = pytest.importorskip("openpyxl").Workbook()
        sheet = book.active
        sheet.title = "销售"
        sheet["A1"], sheet["C3"], sheet["D3"] = "金额", 0, "=C3+1"
        book.create_sheet("备注")["B2"] = False
    else:
        pytest.importorskip("xlrd")
        book = pytest.importorskip("xlwt").Workbook()
        sheet = book.add_sheet("销售")
        sheet.write(0, 0, "金额")
        sheet.write(2, 2, 0)
        book.add_sheet("备注").write(1, 1, False)
    book.save(data)
    parser.set_pdf(data.getvalue(), "销售." + kind)
    result = run(parser)
    parsed = result[0]["parsed_document"]
    assert parsed["sheet_count"] == 2
    assert parsed["cell_count"] == (4 if kind == "xlsx" else 3)
    path = parser.workspace / Path(parsed["json_paths"][0]).relative_to("/workspace")
    first, second = json.loads(path.read_text())["sheets"]
    assert first["name"] == "销售" and first["cells"]["C3"] == 0
    assert second["cells"]["B2"] is False
    if kind == "xlsx":
        assert first["cells"]["D3"] == {"formula": "=C3+1"}
    assert "单元格坐标" in to_model_message("user", result)["content"][0]["text"]
    assert run(parser) == result and parser.extracts == 1


def test_excel_invalid(parser):
    pytest.importorskip("openpyxl")
    parser.set_pdf(b"broken", "bad.xlsx")
    with pytest.raises(AppError, match="Excel 无法读取"):
        run(parser)


def test_short_inputs_are_unique_across_turns(parser):
    first = run(parser)[0]["parsed_document"]
    parser.set_pdf(make_pdf("SECOND"))
    second = run(parser)[0]["parsed_document"]
    assert second["input_dir"] == "/workspace/inputs/02"
    assert "LOCALCHECK123" in local_path(parser, first["input_dir"] + "/document.md").read_text()
    assert "SECOND" in local_path(parser, second["input_dir"] + "/document.md").read_text()
