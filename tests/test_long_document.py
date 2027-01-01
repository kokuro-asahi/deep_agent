from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.active_context import active_messages
from app.long_document import make_tools, process, spans
from app.model_messages import to_model_message
from app.summary_tools import _preview

PATH = "/workspace/inputs/01/document.md"


class Workspace:
    def __init__(self, text):
        self.files = {PATH: text.encode()}

    def download_files(self, paths):
        return [SimpleNamespace(content=self.files.get(p), error=p not in self.files) for p in paths]

    def upload_files(self, files):
        self.files.update(files)
        return [SimpleNamespace(error=None) for _ in files]


class Model:
    def __init__(self):
        self.calls = []

    def invoke(self, messages, config):
        assert len(messages) == 2 and "nostream" in config["tags"]
        self.calls.append(messages)
        return AIMessage(content="摘要" * 80)


def test_coverage_resume_and_merge():
    text = ("甲" * 650 + "\n第一章\n" + "乙" * 740 + "。") * 23
    ws, model = Workspace(text), Model()
    ranges = list(spans(text, 1000))
    assert "".join(text[a:b] for a, b in ranges) == text
    assert all(0 < b-a <= 1000 for a, b in ranges)
    p = process(ws, model, PATH, "情节", 1000, max_calls=3)
    assert p["status"] == "partial" and p["completed_chunks"] == 3
    done = process(ws, model, PATH, "情节", 1000, max_calls=100)
    assert done["status"] == "completed" and len(done["summary"]) <= 1000
    assert len(model.calls) == len([k for k in ws.files if "/level_" in k])
    assert any("/level_2/" in k for k in ws.files)
    assert process(ws, model, PATH, "情节", 1000, max_calls=0) == done
    assert process(ws, model, PATH, "人物", 1000, max_calls=0)["status"] == "partial"


def test_tools_evidence_and_source_change():
    ws = Workspace("甲" * 9000)
    run, evidence = make_tools(ws, Model(), 8000)
    args = dict(file_path=PATH, objective="情节", extraction_requirements=["人物"])
    result = run.invoke(args)
    assert result["total_chunks"] == 3
    ref = dict(job_id=result["job_id"], chunk=1)
    assert evidence.invoke(ref)["next_offset"] == 3000
    assert evidence.invoke(dict(**ref, offset=3000))["text"] == "甲"*1000
    ws.files[PATH] = b"updated"
    with pytest.raises(ValueError, match="变化"):
        evidence.invoke(ref)
    with pytest.raises(ValueError):
        run.invoke(dict(args, file_path="/workspace/inputs/../secrets"))


def test_word_prompt_and_active_synthesis():
    parsed = dict(status="ready", format="docx", markdown_bytes=500000, line_count=40000)
    message = str(to_model_message("user", [dict(type="file", parsed_document=parsed)]))
    assert "process_long_document" in message and "limit=40000" not in message
    messages = []
    for i, tool in enumerate(["process_long_document", "read_file", "execute", "execute"]):
        call = dict(id=str(i), name=tool, args={"file_path": PATH})
        messages.extend([AIMessage(content="", tool_calls=[call]),
                         ToolMessage(content="资料"*4000, tool_call_id=str(i), name=tool)])
    view = active_messages(messages, _preview)
    assert view[1].text == messages[1].text and view[3].text == messages[3].text


def test_sandbox_graph_uses_isolated_calls(monkeypatch):
    from app.runtime import AgentRuntime
    from app.sandbox.backend import TencentSandboxBackend
    from deepagents import create_deep_agent
    from test_subagents import ToolModel, settings
    ws = Workspace("故事" * 11000)
    runtime = AgentRuntime(settings(sandbox_enabled=True, subagents_enabled=False))
    runtime.sandbox_manager = SimpleNamespace(settings=runtime.settings)
    monkeypatch.setattr(TencentSandboxBackend, "download_files", lambda self, paths: ws.download_files(paths))
    monkeypatch.setattr(TencentSandboxBackend, "upload_files", lambda self, files: ws.upload_files(files))
    call = dict(id="doc", name="process_long_document",
                args=dict(file_path=PATH, objective="归纳", extraction_requirements=["人物"]))
    model = ToolModel(responses=[AIMessage(content="", tool_calls=[call]),
                                 AIMessage(content="第一块"), AIMessage(content="第二块"),
                                 AIMessage(content="综合完成")])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    events = list(graph.stream({"messages": [("user", "总结文档")]}, stream_mode=["messages", "values"]))
    result = [item for mode, item in events if mode == "values"][-1]
    visible = [event[0].text for mode, event in events if mode == "messages" and isinstance(event[0], AIMessage)]
    assert "第一块" not in visible and "第二块" not in visible
    assert result["messages"][-1].text == "综合完成"
    assert "第二块" in result["messages"][-2].text
    assert len(model.received[1]) == len(model.received[2]) == 2
    assert "故事" * 10 not in str(model.received[-1])


def test_incomplete_output_is_not_cached():
    ws = Workspace("甲" * 2000)

    class Truncated:
        def invoke(self, messages, config):
            return AIMessage(content="未完成", response_metadata={"finish_reason": "length"})

    with pytest.raises(ValueError, match="不完整"):
        process(ws, Truncated(), PATH, "人物", 1000)
    assert not any("/level_" in path or path.endswith("/summary.json") for path in ws.files)


def test_million_characters_resume_across_batches():
    ws = Workspace("正文" * 500000)
    model = Model()
    tools = make_tools(ws, model, 50000, chunk_chars=20000)
    args = dict(file_path=PATH, objective="剧情", extraction_requirements=["转折"])
    first = tools[0].invoke(args)
    assert first["status"] == "partial" and first["completed_chunks"] == 32
    result = tools[0].invoke(args)
    assert result["status"] == "completed" and result["total_chunks"] == 50
    assert len(model.calls) == 50
    assert len(result["summary"]) <= 12000

@pytest.mark.parametrize("total, split", [(49999, False), (50000, False), (50001, True)])
def test_fixed_threshold_for_combined_attachments(total, split):
    files = [dict(type="file", parsed_document=dict(status="ready", format="docx",
                  estimated_tokens=n, total_chars=n, line_count=10)) for n in (20000, total-20000)]
    message = str(to_model_message("user", files))
    assert ("process_long_document" in message) is split
    assert "inspect_document" not in message and "total_chars" in message


class Extractor(Model):
    def invoke(self, messages, config):
        import json
        self.calls.append(messages)
        if "只输出 JSON" not in messages[0][1]:
            return AIMessage(content="汇总")
        data = json.loads(messages[1][1])["资料"].split("\n", 1)[1]
        record = dict(kind="fact", subject="甲", text="甲出现", quote=data[:6])
        return AIMessage(content=json.dumps(dict(overview="摘要"*75, records=[record]), ensure_ascii=False))


def test_memory_survives_reduction_resume_and_source_verification():
    text = "".join(f"甲{i:05d}" + "文"*994 for i in range(12))
    ws, model = Workspace(text), Extractor()
    task = dict(mode="extract", objective="人物", requirements=["甲"])
    first = process(ws, model, PATH, task, 1000, max_calls=4)
    _, read = make_tools(ws, model, 8000)
    args = dict(job_id=first["job_id"], query="甲", kind="fact")
    assert len(read.invoke(args)["records"]) == 4
    done = process(ws, model, PATH, task, 1000)
    assert done["memory_count"] == 12 and "甲" not in done["summary"]
    assert len(model.calls) == 12 + 3
    page = read.invoke(args)
    assert len(page["records"]) == 10
    tail = read.invoke(dict(**args, cursor=page["next_cursor"]))
    assert len(tail["records"]) == 2 and tail["next_cursor"] is None
    ref = tail["records"][-1]
    assert read.invoke(dict(job_id=done["job_id"], chunk=ref["chunk"],
                            offset=ref["offset"]))["text"].startswith("甲00011")
    assert not read.invoke(dict(job_id=done["job_id"], kind="question"))["records"]
    ws.files[PATH] = b"changed"
    with pytest.raises(ValueError, match="变化"):
        read.invoke(args)


def test_reject_ambiguous_quote_and_retry():
    ws = Workspace("重复内容" * 1000)
    run, _ = make_tools(ws, Extractor(), 8000)
    with pytest.raises(ValueError, match="引文无效"):
        run.invoke(dict(file_path=PATH, objective="评估", extraction_requirements=["事实"], mode="extract"))
    assert not any("level_0" in key or "summary.json" in key for key in ws.files)


def test_memory_pointer_restored_without_original_conversation():
    import json
    from app.agent_execution_guard import ExecutionGuard, ExecutionMiddleware, current_guard
    from app.config import Settings
    guard = ExecutionGuard(Settings(), None, active_skill_ids=[])
    job = "a"*24
    payload = dict(mode="extract", job_id=job, memory_count=3, status="completed",
                   completed_chunks=1, total_chunks=1, summary="不要复制整份摘要")
    guard.observe(dict(name="process_long_document", args={"file_path": PATH}, id="1"),
                  ToolMessage(content=json.dumps(payload), tool_call_id="1"))
    state = {"task_progress": guard.progress.snapshot([])}
    assert "不要复制" not in str(state)
    new = ExecutionGuard(Settings(), None, active_skill_ids=[])
    token = current_guard.set(new)
    try:
        ExecutionMiddleware().before_model(state, None)
        assert job in new.progress_context([], False)
    finally:
        current_guard.reset(token)
