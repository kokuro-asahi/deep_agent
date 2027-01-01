import asyncio
import json

import pytest
from deepagents import create_deep_agent
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent import AgentClient
from app.errors import AppError, ErrorCode
from app.agent_execution_guard import ExecutionGuard
from app.runtime import AgentRuntime
from test_subagents import ToolModel, settings


def call(index, value="same"):
    return {"id": f"call-{index}", "name": "lookup", "args": {"value": value}}


@pytest.mark.parametrize("name,field", [
    ("write_file", "content"), ("edit_file", "new_string"), ("edit_file", "old_string"),
    ("batch_edit_file", "edits"), ("execute", "command"),
])
def test_clipped_arguments_rejected_before_side_effects(name, field):
    from app.agent_execution_guard import _format_error

    guard = ExecutionGuard(settings(), None)
    text = "PARTS_DI…[历史参数共1500字符，已缩略]"
    value = [{"new_string": text}] if field == "edits" else text
    action = dict(name=name, id="bad", args={field: value})
    assert _format_error(AIMessage(content="", tool_calls=[call(1), action]))[0] == "clipped_arguments"
    assert "缩略" in guard.admit(action)
    assert guard.calls == 0 and not guard.reason
    assert guard.admit(dict(name="write_file", args={"content": "正常省略号…"})) is None


def test_reuse_successful_search_and_skip_duplicate_overwrite():
    guard = ExecutionGuard(settings(), None)
    search = dict(name="bocha_search", id="first", args={"query": "剧本", "count": 5})
    hits = json.dumps({"results": [{"title": "source"}]})
    original = ToolMessage(content=hits, tool_call_id="first")
    guard.observe(search, original)
    write = dict(name="write_file", id="save", args={"file_path": "/workspace/a", "content": "a"})
    guard.observe(write, ToolMessage(content="saved", tool_call_id="save"))
    retry = dict(search, id="second")
    result = guard.blocked(retry, guard.admit(retry))
    assert result.content == hits and result.tool_call_id == "second"
    assert (original.id or original.tool_call_id) in guard.progress_context([], False)
    assert "跳过" in guard.admit(write)
    assert guard.admit(dict(write, args={**write["args"], "content": "b"})) is None
    assert guard.admit(dict(search, args={**search["args"], "count": 10})) is None
    guard.observe(dict(name="execute", args={"command": "update"}), ToolMessage(content="ok", tool_call_id="e"))
    assert guard.admit(write) is None


def test_interleaved_report_failures_require_repair_before_retry():
    guard = ExecutionGuard(settings(), None, active_skill_ids=["input-tv-evaluation"])
    root = "/workspace/tv-evaluation/task-001"
    script = "/skills/input-tv-evaluation/scripts/build_report.py"
    check = dict(name="execute", args={"command": f"python {script} --check {root}"})
    build = dict(name="execute", args={"command": f"python {script} {root} 2>&1"})
    for i, action in enumerate([build, check, build]):
        assert guard.admit(action) is None
        guard.observe(action, ToolMessage(content="meta.json title: Field required", status="error", tool_call_id=str(i)))
        guard.observe(call(i), ToolMessage(content="ok", tool_call_id="r"))
    assert "三次" in guard.admit(check) and not guard.reason
    assert guard.progress.snapshot([])["repair"]["files"] == ["meta.json"]
    write = dict(name="edit_file", args={"file_path": root + "/parts/meta.json"})
    guard.observe(write, ToolMessage(content="ok", tool_call_id="fix"))
    assert guard.admit(check) is None
    guard.observe(check, ToolMessage(content=json.dumps(dict(status="checked", checked=["meta.json"], missing=[])),
                                     tool_call_id="done"))
    assert guard.progress.checked["checked"] == ["meta.json"] and not guard.progress.repair


def test_repeated_read_pause_is_temporary_and_distinguishes_pages():
    from types import SimpleNamespace

    guard = ExecutionGuard(settings(tool_repeat_warning_threshold=3), None)
    tools = [SimpleNamespace(name=name) for name in ("read_file", "edit_file")]
    request = SimpleNamespace(system_message=None, tools=tools, tool_choice=None,
                              override=lambda **kw: SimpleNamespace(**kw))
    for i in range(6):
        guard.observe(dict(name="read_file", args={"offset": i}),
                      ToolMessage(content=str(i), tool_call_id=str(i)))
    assert guard.prepare(request).tools == tools
    for i in range(6):
        guard.observe(dict(name="read_file", args={"offset": i % 2}),
                      ToolMessage(content=str(i % 2), tool_call_id=str(i)))
    assert guard.prepare(request).tools == tools[1:]
    assert guard.prepare(request).tools == tools


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("mode", ["repeat", "parallel", "ignores_stop"])
def test_main_graph_stops_and_can_continue_next_turn(monkeypatch, stream, mode):
    executed = []

    def lookup(value: str):
        """Read a value."""
        executed.append(value)
        return value

    config = settings(max_tool_calls=2 if mode == "parallel" else 20,
                      tool_repeat_warning_threshold=3, tool_repeat_block_threshold=5)
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    responses = [AIMessage(content="", tool_calls=[call(i)]) for i in range(5)]
    if mode == "parallel":
        responses = [AIMessage(content="", tool_calls=[call(i, str(i)) for i in range(4)])]
    if mode == "ignores_stop":
        responses.append(AIMessage(content="", tool_calls=[call(6)]))
    else:
        responses.append(AIMessage(content="已保留当前进度"))
    responses.append(AIMessage(content="新一轮完成"))
    model = ToolModel(responses=responses)
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [lookup])
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    monkeypatch.setattr(runtime, "get_agent", lambda skills: graph)
    monkeypatch.setattr("app.agent.runtime", runtime)
    client = AgentClient(config)

    async def turn():
        args = ([{"role": "user", "content": "查一下"}], "user", "thread", 1, [])
        if stream:
            events = []
            try:
                async for event in client.astream_events(*args):
                    events.append(event)
            finally:
                if mode == "ignores_stop":
                    assert all("call-6" not in str(event) for event in events)
            return "".join(event["text"] for event in events if event["type"] == "text")
        return (await client.ainvoke(*args))["message"]

    async def run():
        if mode == "ignores_stop":
            with pytest.raises(AppError, match="未完成交付") as failure:
                await turn()
            assert failure.value.code == ErrorCode.TOOL_CALL_FAILED
            assert failure.value.retryable
        else:
            assert "已保留" in await turn()
        assert len(executed) == (2 if mode == "parallel" else 5)
        assert "仅用文字" in model.received[-1][0].text
        if mode != "parallel":
            assert "连续调用" in model.received[3][0].text
        assert await turn() == "新一轮完成"
        assert "仅用文字交接" not in model.received[-1][0].text

    asyncio.run(run())


def test_revisions_track_individual_outputs_across_reworded_batches():
    guard = ExecutionGuard(settings(task_max_revision_rounds=2), None)
    for i in range(4):
        description = json.dumps(dict(version=1, objective=f"修订稿件{i}", outputs=[
            dict(id="scene-01", path="01.md", acceptance=["完整"]),
            dict(id=f"other-{i}", path=f"other-{i}.md", acceptance=["完整"]),
        ]))
        refusal = guard.admit(dict(name="task", args=dict(description=description, subagent_type="general-purpose")))
        assert bool(refusal) == (i == 3)
    assert guard.tasks == 3


def test_polling_and_changing_results_do_not_trip_loop_guard():
    guard = ExecutionGuard(settings(), None)
    for i in range(8):
        guard.observe(call(i), ToolMessage(content=str(i), tool_call_id=str(i)))
    for i in range(8):
        guard.observe(dict(call(i), name="get_video_status"), ToolMessage(content="processing", tool_call_id=str(i)))
    assert not guard.reason


def test_loop_leaves_bounded_room_to_publish_saved_work():
    guard = ExecutionGuard(settings(tool_repeat_block_threshold=5), None)
    guard.observe(dict(name="write_file", args={"file_path": "/workspace/draft.md"}),
                  ToolMessage(content="saved", tool_call_id="save"))
    for i in range(5):
        guard.observe(call(i), ToolMessage(content="same", tool_call_id=str(i)))
    assert guard.closing()
    assert guard.admit(call(6))
    assert guard.admit(dict(name="task", args={"description": "展开新任务"}))
    for i in range(5):
        assert guard.admit(dict(name="publish_sandbox_files", args={"manifest_path": str(i)})) is None
    assert guard.admit(dict(name="execute", args={"command": "echo test"}))


def test_native_file_result_reused_without_new_task_or_artifact():
    from langgraph.types import Command

    guard = ExecutionGuard(settings(), None)
    task = dict(name="task", id="first", args={"description": "写第一章", "subagent_type": "general-purpose"})
    assert guard.admit(task) is None
    content = json.dumps(dict(status="completed", task_id="sub-1", result="第一章",
                              files=[{"path": "/workspace/01.md"}], artifacts=[{"id": "old"}]))
    guard.observe(task, Command(update={"messages": [ToolMessage(content=content, tool_call_id="first")]}))
    retry = dict(task, id="second")
    reused = guard.blocked(retry, guard.admit(retry))
    assert reused.tool_call_id == "second"
    payload = json.loads(reused.content)
    assert payload["reused"] and payload["task_id"] == "sub-1" and "artifacts" not in payload
    assert guard.tasks == 1


def test_usage_totals_do_not_trigger_finalization():
    guard = ExecutionGuard(settings(), None)
    guard.total = 500
    guard.account(tokens=10_000_000)
    assert guard.admit(call(1)) is None
    assert (guard.total, guard.tokens) == (501, 10_000_000)
    assert not guard.closing()


def test_local_tool_budget_and_deadline_restrict_dispatch():
    guard = ExecutionGuard(settings(max_tool_calls=20), None)
    guard.calls = 17
    assert guard.admit(dict(name="task", args={"description": "新任务"}))
    assert guard.admit(dict(name="publish_sandbox_files", args={})) is None
    guard.calls = 20
    assert guard.admit(dict(name="publish_sandbox_files", args={}))
    timed = ExecutionGuard(settings(run_max_duration_seconds=10), None)
    timed.started -= 11
    assert timed.admit(call(1))


def test_repeated_tool_error_across_modified_arguments_stops():
    guard = ExecutionGuard(settings(), None)
    for i in range(3):
        guard.observe(call(i, str(i)), ToolMessage(content="不可用", status="error", tool_call_id=str(i)))
    assert "相同错误" in guard.reason


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("recover", [True, False])
@pytest.mark.parametrize("leaked", [
    '<｜DSML｜ calls>\n<｜DSML｜ invoke name="execute">bad</｜DSML｜ calls>',
    '</tool_call>',
])
def test_dsml_retries_without_executing_text(monkeypatch, stream, recover, leaked):
    from app.errors import AppError

    config = settings()
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    model = ToolModel(responses=[AIMessage(content=leaked), AIMessage(content="完成" if recover else leaked)])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    monkeypatch.setattr(runtime, "get_agent", lambda skills: graph)
    monkeypatch.setattr("app.agent.runtime", runtime)
    client = AgentClient(config)
    args = ([{"role": "user", "content": "生成报告"}], "user", "thread", 1, [])
    chunks = []

    async def run():
        if stream:
            async for text in client.astream_text(*args):
                chunks.append(text)
        else:
            chunks.append((await client.ainvoke(*args))["message"])

    if recover:
        asyncio.run(run())
        assert "".join(chunks) == "完成"
    else:
        with pytest.raises(AppError, match="工具指令格式异常"):
            asyncio.run(run())
        assert not chunks
    assert len(model.received) == (2 if recover else 4)


def test_report_requires_both_downloads():
    from app.errors import AppError

    guard = ExecutionGuard(settings(), None)
    guard.observe(dict(name="write_file", args={"file_path": "/workspace/script-evaluation/part.md"}),
                  ToolMessage(content="saved", tool_call_id="save"))
    files = []
    for name in ["report.md", "report.pdf"]:
        with pytest.raises(AppError, match="尚未完整发布"):
            guard.check_delivery()
        files.append(dict(file_name=name, url="https://example.com/" + name))
        guard.observe(dict(name="publish_sandbox_files", args={}),
                      ToolMessage(content=json.dumps(dict(status="succeeded", files=files)),
                                  name="publish_sandbox_files", tool_call_id=name))
    guard.check_delivery()


def test_child_repeated_writes_with_interleaved_reads():
    guard = ExecutionGuard(settings(), None, child=True)
    write = dict(name="write_file", args={"file_path": "/workspace/subtasks/sub_1/part.md", "content": "正文"})
    for index in range(3):
        guard.observe(call(index), ToolMessage(content="read", tool_call_id=str(index)))
        guard.observe(write, ToolMessage(content="saved", tool_call_id=str(index)))
    assert guard.admit(write)
    assert guard.admit(dict(name="edit_file", args={"file_path": "/workspace/subtasks/sub_1/progress.json"})) is None


@pytest.mark.parametrize("marker", [
    "<tool_call>", "</tool_call>",
    "<｜DSML｜calls>", "<｜DSML｜function_calls>", "<｜DSML｜tool_calls>",
    '<｜DSML｜invoke name="lookup">', '<｜DSML｜ parameter name="value">',
    "</｜DSML｜invoke>", "<|DSML| calls>", "</|DSML|parameter>", "<｜DSML|invoke>",
])
def test_dsml_variants_reject_batch_and_filter_split_chunks(marker):
    from langchain_core.messages import AIMessageChunk
    from app.agent_execution_guard import _format_error
    from app.agent import _StreamTextFilter

    message = AIMessage(content="开始" + marker, tool_calls=[call(1)])
    assert _format_error(message)[0] == "dsml"
    stream = _StreamTextFilter()
    chunks = ["开始", *marker, "隐藏"]
    assert "".join(stream.feed(AIMessageChunk(content=c, id="a")) for c in chunks) == "开始"
    assert stream.feed(AIMessageChunk(content="完成", id="b")) == "完成"


def test_dsml_near_matches_preserve_text():
    from langchain_core.messages import AIMessageChunk
    from app.agent_execution_guard import _format_error
    from app.agent import _StreamTextFilter

    text = "DSML <invoke>1 < 2</invoke> <|DSMLX|> <｜DSML示例>"
    assert _format_error(AIMessage(content=text)) is None
    stream = _StreamTextFilter()
    assert "".join(stream.feed(AIMessageChunk(content=c, id="a")) for c in text) == text


def test_split_dsml_does_not_leak_or_hide_retry():
    from langchain_core.messages import AIMessageChunk
    from app.agent import _StreamTextFilter

    stream = _StreamTextFilter()
    chunks = ["准备合并<｜D", "SML｜ calls>\n<", "｜DSML｜ invoke", " command>"]
    assert "".join(stream.feed(AIMessageChunk(content=text, id="first")) for text in chunks) == "准备合并"
    assert stream.feed(AIMessageChunk(content="已交付", id="retry")) == "已交付"
    assert stream.feed(AIMessageChunk(content="1 <")) == "1 "
    assert stream.feed(AIMessageChunk(content=" 2")) == "< 2"


def test_async_dsml_retry_dispatches_only_structured_call():
    from langchain.agents.middleware import ModelResponse
    from langchain_core.messages import SystemMessage
    from app.agent_execution_guard import ExecutionMiddleware, current_guard
    from types import SimpleNamespace

    request = SimpleNamespace(system_message=SystemMessage(content="test"), tools=[], tool_choice=None)
    request.override = lambda **kwargs: SimpleNamespace(**{**vars(request), **kwargs})
    attempts = []

    async def handler(prepared):
        attempts.append(prepared)
        if len(attempts) == 1:
            return ModelResponse(result=[AIMessage(content="<｜DSML｜ calls>")])
        return ModelResponse(result=[AIMessage(content="", tool_calls=[call(1)])])

    token = current_guard.set(ExecutionGuard(settings(), None, child=True))
    try:
        result = asyncio.run(ExecutionMiddleware().awrap_model_call(request, handler))
    finally:
        current_guard.reset(token)
    assert len(attempts) == 2
    assert "原生 tool_calls" in attempts[1].system_message.text
    assert result.result[0].tool_calls[0]["name"] == "lookup"


def test_plan_reminder_tracks_elapsed_time_calls_and_real_changes(monkeypatch):
    now = 1000
    monkeypatch.setattr("app.agent_execution_guard.monotonic", lambda: now)
    guard = ExecutionGuard(settings(), None)
    todos = [{"content": "检索", "status": "in_progress"}, {"content": "报告", "status": "pending"}]
    assert not guard.plan_reminder(todos)
    guard.calls = 4
    now += 89
    assert not guard.plan_reminder(todos)
    guard.calls += 1
    assert "write_todos" in guard.plan_reminder(todos)
    now += 1
    assert not guard.plan_reminder(todos)
    now += 89
    assert "write_todos" in guard.plan_reminder(todos)
    guard.calls += 5
    todos[0]["status"] = "completed"
    todos[1]["status"] = "in_progress"
    assert not guard.plan_reminder(todos)
    guard.calls += 1
    assert not guard.plan_reminder(todos)
    todos[1]["status"] = "completed"
    assert not guard.plan_reminder(todos)
    now += 100
    assert not guard.plan_reminder(todos)
    assert not guard.plan_reminder([])
    guard.calls += 10
    assert not guard.plan_reminder([])


@pytest.mark.parametrize("fail_again", [False, True])
def test_invalid_report_call_retries_whole_batch(fail_again):
    from types import SimpleNamespace
    from langchain.agents.middleware import ModelResponse
    from app.agent_execution_guard import ExecutionMiddleware
    from app.errors import AppError

    request = SimpleNamespace(system_message=None, override=lambda **kw: SimpleNamespace(**kw))
    attempts = []

    def handler(prepared):
        attempts.append(prepared)
        if len(attempts) == 1 or fail_again:
            return ModelResponse(result=[AIMessage(
                content="现在提交报告", tool_calls=[dict(call(1), name="write_todos")],
                invalid_tool_calls=[dict(name="submit_tv_report", args='{"report":[}', id="bad")],
            )])
        return ModelResponse(result=[AIMessage(content="", tool_calls=[dict(call(2), name="submit_tv_report")])])

    if fail_again:
        with pytest.raises(AppError, match="工具参数仍无效"):
            ExecutionMiddleware().wrap_model_call(request, handler)
    else:
        response = ExecutionMiddleware().wrap_model_call(request, handler)
        assert [c["name"] for c in response.result[0].tool_calls] == ["submit_tv_report"]
    assert len(attempts) == (4 if fail_again else 2)
    assert "有效 JSON" in attempts[1].system_message.text


def test_parallel_chunks_with_same_output_have_independent_revision_limits():
    guard = ExecutionGuard(settings(task_max_revision_rounds=1), None)

    def dispatch(chunk, revision):
        paths = [f"/workspace/chunks/chunk_{chunk:03}.txt", "/workspace/rules.md"]
        if revision:
            paths.reverse()
        description = json.dumps(dict(
            version=1, objective=f"提取分块，修订 {revision}",
            inputs=[dict(path=path) for path in paths],
            outputs=[dict(id="extraction", path="extraction.json", acceptance=["完整"])],
        ))
        return guard.admit(dict(name="task", args=dict(description=description, subagent_type="general-purpose")))

    for chunk in range(1, 6):
        assert dispatch(chunk, 0) is None
    assert dispatch(4, 1) is None
    assert "返工上限" in dispatch(4, 2)
    assert dispatch(5, 1) is None


@pytest.mark.parametrize("stream", [True, False])
@pytest.mark.parametrize("publish", [True, False])
def test_tv_report_retries_unpublished_answer(monkeypatch, stream, publish):
    def publish_sandbox_files(manifest_path: str):
        """Publish the validated report."""
        return json.dumps({"status": "succeeded", "files": [
            {"file_name": name, "url": "https://example.com/" + name} for name in ("tv.pdf", "tv.md")]})

    config = settings()
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    responses = [AIMessage(content="", tool_calls=[dict(
        name="write_file", id="save", args={"file_path": "/workspace/tv-evaluation/test/parts/meta.json",
                                            "content": "{}"})]), AIMessage(content="虚假交付")]
    if publish:
        responses += [AIMessage(content="", tool_calls=[dict(
            name="publish_sandbox_files", id="publish", args={"manifest_path": "/workspace/manifest.json"})]),
            AIMessage(content="已交付两个文件")]
    else:
        responses += [AIMessage(content="虚假交付") for _ in range(3)]
    model = ToolModel(responses=responses)
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [publish_sandbox_files])
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    monkeypatch.setattr(runtime, "get_agent", lambda skills: graph)
    monkeypatch.setattr("app.agent.runtime", runtime)
    client = AgentClient(config)
    chunks = []

    async def run():
        args = ([{"role": "user", "content": "评估"}], "user", "thread", 1, ["input-tv-evaluation"])
        if stream:
            async for event in client.astream_events(*args):
                if event["type"] == "text":
                    chunks.append(event["text"])
        else:
            chunks.append((await client.ainvoke(*args))["message"])

    if publish:
        asyncio.run(run())
        assert "".join(chunks) == "已交付两个文件"
    else:
        with pytest.raises(AppError, match="尚未完整发布"):
            asyncio.run(run())
        assert not chunks
    assert len(model.received) == len(responses)


def test_execute_failed_exit_status():
    guard = ExecutionGuard(settings(), None)
    message = ToolMessage(content="missing\n[Command failed with exit code 2]", tool_call_id="run")
    guard.observe(dict(name="execute", args={"command": "ls missing"}), message)
    assert message.status == "error"


def test_report_plan_requires_publication_before_first_write():
    guard = ExecutionGuard(settings(), None, active_skill_ids=["input-tv-evaluation"])
    guard.check_delivery()
    guard.observe(dict(name="write_todos", args={"todos": [
        {"status": "pending", "content": "渲染PDF主报告并发布"}]}),
        ToolMessage(content="updated", tool_call_id="plan"))
    with pytest.raises(AppError, match="尚未完整发布"):
        guard.check_delivery()


def test_format_streak_resets_but_total_survives(caplog):
    from langchain.agents.middleware import ModelResponse

    guard = ExecutionGuard(settings(max_consecutive_format_errors=1, max_total_format_errors=2), None)
    errors = guard.format_errors
    mixed = ModelResponse(result=[AIMessage(content="<｜DSML｜ calls>" + "private-text",
                                            tool_calls=[call(1, "private-args")])])
    valid = ModelResponse(result=[AIMessage(content="", tool_calls=[call(2)])])
    for _ in range(2):
        assert "原生 tool_calls" in errors.correction(mixed, guard)
        assert errors.correction(valid, guard) is None
    with pytest.raises(AppError, match="工具指令格式异常"):
        errors.correction(mixed, guard)
    assert "kind=dsml consecutive=1 total=3 stop=True" in caplog.text
    assert "private-" not in caplog.text


@pytest.mark.parametrize("command", [
    "python3 - <<'EOF'\nprint('未完成",
    "cat > draft.py <<EOF\n" + "正文" * 50 + "\nEOF",
    "python3 - <<'PY'\nprint('" + "正文" * 50 + "')\nPY",
    """cd /workspace && python3 -c "json.dump(d,open('adaptation.json','w'))" """,
])
def test_novel_blocks_inline_report_before_execution(command):
    call = dict(name="execute", args={"command": command})
    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    assert "edit_file" in guard.admit(call)
    assert guard.calls == 0
    assert ExecutionGuard(settings(), None, active_skill_ids=[]).admit(call) is None
    call["args"]["command"] = "python3 - <<'EOF'\nprint(1)\nEOF"
    assert guard.admit(call) is None


def test_novel_script_preflight(tmp_path):
    import subprocess
    from langgraph.prebuilt.tool_node import ToolCallRequest
    from app.agent_execution_guard import checked_script_request

    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    command = "cd 'my dir' && python3 '修改 JSON.py' value"
    call = dict(name="execute", args={"command": command}, id="check", type="tool_call")
    request = ToolCallRequest(tool_call=call, tool=None, state={}, runtime=None)
    checked = checked_script_request(request, guard).tool_call["args"]["command"]
    assert call["args"]["command"] == command
    assert "compile(" in checked
    folder = tmp_path / "my dir"
    folder.mkdir()
    script = folder / "修改 JSON.py"
    script.write_text("print(")
    failed = subprocess.run(checked, shell=True, cwd=tmp_path, capture_output=True)
    assert failed.returncode and b"SyntaxError" in failed.stderr
    script.write_text("import sys; print(sys.argv[1])")
    assert subprocess.check_output(checked, shell=True, cwd=tmp_path) == b"value\n"


def test_novel_repeated_edit_and_masked_workflow_failure():
    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    edit = dict(name="execute", args={"command": "json.dump(d,open('overview.json','w'))"})
    for _ in range(2):
        assert guard.admit(edit) is None
        guard.observe(edit, ToolMessage(content="353", tool_call_id="write"))
        guard.observe(dict(name="read_file", args={}), ToolMessage(content="read", tool_call_id="read"))
    assert "相同结果" in guard.admit(edit)
    changed = dict(name="execute", args={"command": "json.dump(new,open('overview.json','w'))"})
    assert guard.admit(changed) is None
    guard.observe(changed, ToolMessage(content="280", tool_call_id="changed"))
    assert guard.admit(edit) is None
    command = dict(name="execute", args={"command": "python workflow.py deliver | tail -40"})
    for skills, status in [(["小说改编开发助手"], "error"), ([], "success")]:
        message = ToolMessage(content="[FAIL] bad hook\n[Command succeeded with exit code 0]", tool_call_id="run")
        ExecutionGuard(settings(), None, active_skill_ids=skills).observe(command, message)
        assert message.status == status


def test_novel_dsml_recovery_preserves_progress():
    from langchain.agents.middleware import ModelResponse

    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    response = ModelResponse(result=[AIMessage(content="<｜DSML｜ calls>")])
    correction = guard.format_errors.correction(response, guard)
    assert "原生 tool_calls" in correction and "保留已验证的分块" in correction
    guard.reason = "重复修改已停止"
    handoff = guard.finish_model(response)
    assert guard.forced_handoff and "重复修改已停止" in handoff.result[0].text
    assert "DSML" not in handoff.result[0].text
    assert guard.format_errors.correction(handoff, guard) is None


def test_novel_delivery_requires_distinct_files_in_one_receipt():
    from langchain.agents.middleware import ModelResponse

    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    def command(text):
        guard.observe(dict(name="execute", args={"command": text}), ToolMessage(content="ok", tool_call_id="cmd"))

    command("python3 /skills/小说改编开发助手/scripts/check_runtime.py core")
    command("cd /workspace/novel-adaptation && python3 workflow.py status")
    guard.check_delivery()
    command("cd /workspace/novel-adaptation && python3 workflow.py split")
    assert "publish_sandbox_files" in guard.retry_delivery(ModelResponse(result=[AIMessage(content="结束")]))
    pdf, points, scenes = "《书》影视化改编开发评估报告.pdf", "全书情节点完整清单.md", "原著名场面完整摘录.md"

    def receipt(names):
        files = [dict(file_name=n, url=f"https://example.com/{i}") for i, n in enumerate(names)]
        guard.observe(dict(name="publish_sandbox_files", args={"manifest_path": "/workspace/novel-adaptation/delivery_manifest.json"}),
                      ToolMessage(content="ok", artifact=dict(status="succeeded", files=files), tool_call_id="publish"))

    for names in ([pdf, points, points], [scenes], [pdf, points, "其他.md"], ["其他.pdf", points, scenes]):
        receipt(names)
        with pytest.raises(AppError, match="尚未完整发布"):
            guard.check_delivery()
    receipt([pdf, points, scenes])
    guard.check_delivery()


def test_novel_pause_and_child_do_not_require_publication():
    for options in (dict(child=True), dict(user_text="请暂停，保存当前进度")):
        guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"], **options)
        guard.observe(dict(name="write_file", args={"file_path": "/workspace/novel-adaptation/PROGRESS.md"}),
                      ToolMessage(content="ok", tool_call_id="save"))
        guard.check_delivery()


def test_repeat_prompt_respects_tool_availability():
    from types import SimpleNamespace

    guard = ExecutionGuard(settings(), None)
    request = SimpleNamespace(system_message=None, tools=[SimpleNamespace(name="execute")],
                              tool_choice=None, override=lambda **kw: SimpleNamespace(**kw))
    guard.repeats = guard.warning - 1
    assert "DSML" not in guard.prepare(request).system_message.text
    guard.repeats += 1
    warning = guard.prepare(request).system_message.text
    assert "原生 tool_calls" in warning and "完整 JSON 对象" in warning and "DSML" in warning
    guard.reason = "工具连续返回相同结果"
    stopped = guard.prepare(request)
    assert not stopped.tools
    assert "只能用纯文本" in stopped.system_message.text
    assert "原生 tool_calls" not in stopped.system_message.text

def test_same_task_error_counts_once_per_model_response():
    guard = ExecutionGuard(settings(), None)
    for attempt in range(3):
        calls = [dict(name="task", id=f"{attempt}-{index}", args={"description": f"写第{index}段"})
                 for index in range(5)]
        guard.begin_task_batch([AIMessage(content="", tool_calls=calls)])
        for item in calls:
            guard.observe(item, ToolMessage(tool_call_id=item["id"],
                          content=json.dumps({"status": "failed", "error": "缺少共享材料"})))
        assert guard.repeats == attempt + 1
        assert bool(guard.reason) == (attempt == 2)


def test_novel_split_redirects_changing_source_probes_before_dispatch():
    from types import SimpleNamespace

    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    tools = [SimpleNamespace(name=name) for name in ("execute", "read_file", "task")]
    request = SimpleNamespace(system_message=None, tools=tools, tool_choice=None,
                              override=lambda **kw: SimpleNamespace(**kw))

    def execute(command, output):
        call = dict(name="execute", args={"command": command})
        assert guard.admit(call) is None
        guard.observe(call, ToolMessage(content=output, tool_call_id="shell"))

    execute("python3 workflow.py split --batch-size 16", "chunk_001 缺失，请补提取\nchunk_002 缺失，请补提取")
    execute("tail -c 3000 chunks/chunk_002.txt", "ending")
    assert guard.prepare(request).tools == tools
    execute("""python3 -c "print(open('原文.txt').read()[120:150])" """, "excerpt")
    redirected = guard.prepare(request)
    assert redirected.tools == tools[1:]
    assert "chunk_001、chunk_002" in redirected.system_message.text
    guard.observe(dict(name="read_file", args={}), ToolMessage(content="template", tool_call_id="read"))
    assert guard.prepare(request).tools == tools
    guard.observe(dict(name="task", args={}), ToolMessage(content="{}", tool_call_id="child"))
    assert "本批待提取" not in guard.prepare(request).system_message.text


def test_child_repeated_edit_requires_inspection_and_preserves_denial_reason():
    from types import SimpleNamespace

    guard = ExecutionGuard(settings(), None, child=True)
    tools = [SimpleNamespace(name=name) for name in ("edit_file", "read_file", "batch_edit_file")]
    request = SimpleNamespace(system_message=None, tools=tools, tool_choice=None,
                              override=lambda **kw: SimpleNamespace(**kw))
    edit = dict(name="edit_file", id="edit", args={"file_path": "45-56.md", "old_string": "a", "new_string": "ab"})
    for i in range(2):
        assert guard.admit(edit) is None
        guard.observe(edit, ToolMessage(content="ok", tool_call_id=str(i)))
        assert guard.prepare(request).tools == (tools if i == 0 else [tools[1]])
    guard.observe(dict(name="read_file", args={}), ToolMessage(content="ab", tool_call_id="read"))
    assert guard.prepare(request).tools == tools
    guard.blocked(edit, "已停止重复调用，请用已有成果收尾")
    guard.observe(dict(name="edit_file", args={"file_path": "progress.json"}),
                  ToolMessage(content="ok", tool_call_id="progress"))
    assert guard.interrupted and not guard.reason
    assert guard.blocked_reason == "已停止重复调用，请用已有成果收尾"


def test_empty_scene_slices_redirect_before_fourth_scan_and_allow_delivery():
    from types import SimpleNamespace

    guard = ExecutionGuard(settings(max_tool_calls=200, tool_repeat_warning_threshold=5), None)
    tools = [SimpleNamespace(name=n) for n in ("execute", "write_file")]
    request = SimpleNamespace(system_message=None, tools=tools, tool_choice=None,
                              override=lambda **kw: SimpleNamespace(**kw))

    def scan(i):
        cmd = f"python3 - <<'EOF'\nprint(m.group(1),'|',s[{i}:{i+50}])\nEOF"
        return dict(name="execute", args={"command": cmd})

    for i in (770, 820, 870):
        assert guard.admit(scan(i)) is None
        result = ToolMessage(content="1-01 | \n10-10 | \n\n[Command succeeded with exit code 0]", tool_call_id=str(i))
        guard.observe(scan(i), result)
        assert "本页有效场次 0" in result.content
    prepared = guard.prepare(request)
    assert "连续 3 次" in prepared.system_message.text
    assert prepared.tools == tools[1:]
    assert "切片" in guard.admit(scan(920))
    assert guard.calls == 3 and not guard.reason
    write = dict(name="write_file", args={"file_path": "/workspace/report.md"})
    assert guard.admit(write) is None
    guard.observe(write, ToolMessage(content="ok", tool_call_id="saved"))
    assert guard.prepare(request).tools == tools and not guard.reason


def test_read_result_warning_resets_on_progress_and_ignores_writes():
    guard = ExecutionGuard(settings(), None)
    for i in range(3):
        guard.observe(dict(name="read_file", args={"offset": i}),
                      ToolMessage(content="same", tool_call_id=str(i)))
    assert guard.read_count == 3 and guard.repeats == 1
    guard.observe(dict(name="read_file", args={"offset": 4}), ToolMessage(content="new", tool_call_id="4"))
    assert guard.read_count == 1
    for i in range(6):
        guard.observe(dict(name="execute", args={"command": f"echo {i} > report"}),
                      ToolMessage(content="ok", tool_call_id=str(i)))
    assert not guard.read_count and not guard.reason


@pytest.mark.parametrize("child", [False, True])
def test_progress_survives_message_summary_and_uses_live_plan(child):
    guard = ExecutionGuard(settings(), None, child=child, user_text="交付报告")
    todos = [{"content": "整理", "status": "in_progress"}]
    for path, status in [("/done", "success"), ("/failed", "error")]:
        guard.observe(dict(name="write_file", args={"file_path": path}),
                      ToolMessage(content="result", status=status, tool_call_id=path))
    context = guard.progress_context(todos, True)
    assert "交付报告" in context and "in_progress" in context
    assert "/done" in context and "/failed" not in context
    todos[0]["status"] = "completed"
    context = guard.progress_context(todos, False)
    assert "completed" in context and "in_progress" not in context and "write_todos" not in context


def test_interleaved_reads_warn_until_results_change_or_file_written():
    guard = ExecutionGuard(settings(tool_repeat_warning_threshold=3), None)

    def observe(name, content):
        guard.observe(dict(name=name, args={"file_path": "/a"}),
                      ToolMessage(content=content, tool_call_id=name))

    for _ in range(2):
        observe("read_file", "a")
        observe("grep", "b")
    observe("read_file", "a")
    assert "交替读取" in guard.progress_context([], False)
    observe("read_file", "changed")
    assert "交替读取" not in guard.progress_context([], False)
    observe("write_file", "ok")
    observe("read_file", "a")
    assert "交替读取" not in guard.progress_context([], False)


def test_progress_escalation_uses_results_not_argument_changes():
    guard = ExecutionGuard(settings(), None)
    guard.progress.sync_plan([])

    def run(name, i, content, error=False):
        guard.observe(dict(name=name, args={"offset": i}, id=str(i)),
                      ToolMessage(content=content, status="error" if error else "success", tool_call_id=str(i)))

    run("read_file", 0, "a")
    for i in range(1, 21):
        run("read_file", i, "a")
        run("list_subagent_tasks", i, "poll")
        warning = guard.progress.warning()
        if i < 5:
            assert not warning
        elif i in (5, 8, 12, 20):
            assert {5: "核对目标", 8: "重新评估", 12: "阻塞原因", 20: "是否收尾"}[i] in warning
    run("grep", 21, "[]")
    run("execute", 22, "private error", True)
    assert guard.progress.stalled == 22
    run("read_file", 23, "new")
    assert guard.progress.stalled == 0
    run("write_todos", 24, "ok")
    assert guard.progress.stalled == 1
    plan = [{"content": "分析", "status": "completed"}]
    snap = guard.progress.snapshot(plan)
    assert snap["calls_since_progress"] == 0 and "private error" not in str(snap)
    run("write_todos", 25, "ok")
    assert guard.progress.snapshot(plan)["calls_since_progress"] == 1
    assert snap["calls_since_progress"] == 0


def test_custom_progress_levels_and_bounded_history():
    from app.task_progress import TaskProgress, thresholds

    assert thresholds("0,1,3,2") == (5, 8, 12, 20)
    progress = TaskProgress("goal", thresholds("1,2,3,4"))
    for i in range(150):
        progress.observe("lookup", i, True, False, str(i))
        progress.record_file(str(i))
    progress.observe("lookup", 149, True, False, "again")
    assert "核对目标" in progress.warning()
    assert len(progress.seen) == 128 and len(progress.files) == len(progress.evidence) == 5


def test_search_progress_ignores_query_echo_and_empty_hits():
    guard = ExecutionGuard(settings(), None)
    for i, hits in enumerate([["a"], ["a"], [], ["b"]]):
        guard.observe(dict(name="bocha_search", args={"query": str(i)}, id=str(i)),
                      ToolMessage(content=json.dumps({"query": str(i), "results": hits}), tool_call_id=str(i)))
        assert guard.progress.stalled == [0, 1, 2, 0][i]


def test_invalid_task_batch_can_be_corrected_without_consuming_dispatches():
    guard = ExecutionGuard(settings(), None)
    for i in range(7):
        task = dict(name="task", id=str(i), args={"description": '{"version":1, bad}'})
        reply = guard.blocked(task, guard.admit(task))
        assert "Invalid JSON" in reply.content and reply.tool_call_id == str(i)
    assert not guard.pending_tasks and not guard.units and guard.tasks == 0
    assert not guard.reason and not guard.interrupted and guard.denials == 0
    assert guard.admit(dict(task, args={"description": "提取第五块"})) is None


def test_pending_task_duplicates_do_not_force_handoff():
    guard = ExecutionGuard(settings(), None)
    task = dict(name="task", id="first", args={"description": "提取第五块"})
    assert guard.admit(task) is None
    for i in range(6):
        duplicate = dict(task, id=str(i))
        reply = guard.blocked(duplicate, guard.admit(duplicate))
        assert "等待已有结果" in reply.content and reply.tool_call_id == str(i)
    assert guard.tasks == 1 and len(guard.pending_tasks) == 1
    assert not guard.reason and not guard.interrupted and guard.denials == 0
    guard.observe(task, ToolMessage(content="failed", status="error", tool_call_id="first"))
    assert not guard.pending_tasks
    assert guard.admit(dict(task, id="retry")) is None


@pytest.mark.parametrize("child,kind,width", [(True, "read_file", 2), (True, "edit_file", 2),
                                              (False, "execute", 13), (False, "mixed", 2)])
def test_repetition_shadow_is_bounded_and_never_blocks(child, kind, width):
    from app.run_timing import GraphTimings

    timings = GraphTimings(task_id="sub_1" if child else None)
    guard = ExecutionGuard(settings(max_tool_calls=500), None, child=child, timings=timings)
    for i in range(253):
        name = ("execute" if i % 2 else "write_file") if kind == "mixed" else kind
        part = i % width
        args = {"file_path": "/private/draft", "offset": part, "limit": 1}
        if name == "edit_file":
            args = dict(file_path="/private/draft", old_string=f"secret{part}", new_string=f"secret{1-part}")
        if name == "execute":
            args = {"command": f"private {part}"}
        if name == "write_file":
            args = dict(file_path="/private/draft", content="secret")
        action = dict(name=name, args=args, id=str(i))
        assert guard.admit(action) is None
        result = ToolMessage(content=f"secret{part}", tool_call_id=str(i))
        assert guard.observe(action, result) is result
    assert not guard.reason and not guard.interrupted and guard.calls == 253
    alerts = [r[4] for r in timings.rows if r[1] == "tool.repetition"]
    assert [a["window"] for a in alerts] == ([12, 40] if width == 2 else [40])
    assert alerts[0]["distinct_calls"] == width
    assert alerts[0]["agent"] == ("subagent" if child else "main")
    assert alerts[0].get("task_id") == ("sub_1" if child else None)
    assert alerts[0]["reverse_edits"] == (11 if kind == "edit_file" else 0)
    assert "secret" not in str(alerts) and "private" not in str(alerts)


def test_repetition_shadow_ignores_new_evidence_and_rearms_after_change():
    from app.run_timing import GraphTimings

    timings = GraphTimings()
    guard = ExecutionGuard(settings(), None, timings=timings)

    def read(n, page, text):
        guard.observe(dict(name="read_file", args=dict(file_path="/a", offset=page), id=str(n)),
                      ToolMessage(content=text, tool_call_id=str(n)))

    for i in range(60):
        read(i, i % 2, str(i))
    for i in range(60):
        read(i, i, "same")
    assert not timings.rows
    for version in ("v1", "v2"):
        for i in range(12):
            read(i, i % 2, version + str(i % 2))
        guard.observe(dict(name="write_todos", args={}), ToolMessage(content="ok", tool_call_id="plan"))
    assert [r[4]["window"] for r in timings.rows] == [12, 12]


def test_repetition_distinguishes_version_returns_from_new_edits():
    from app.run_timing import GraphTimings

    timings = GraphTimings(task_id="sub_1")
    guard = ExecutionGuard(settings(), None, child=True, timings=timings)
    path = "/private/act.md"
    guard.output_paths = {path, "/private/remaining.md"}

    def submit(name, **args):
        guard.observe(dict(name=name, args={"file_path": path, **args}),
                      ToolMessage(content="saved", tool_call_id="save"))

    submit("write_file", content="secret: A")
    for i in range(12):
        # The same two edits append text each time. The file is still growing.
        submit("edit_file", old_string="A", new_string=str(i % 2) + "A")
    assert not timings.rows
    for i in range(12):
        submit("edit_file", old_string="AB"[i % 2], new_string="BA"[i % 2])
    alert, = [r[4] for r in timings.rows]
    assert alert["known_versions"] == 2 and alert["version_returns"] == 10
    assert alert["unsaved_outputs"] == 1 and alert["missing_count"] is None
    assert "secret" not in str(alert) and "private" not in str(alert)


def test_file_version_replay_discards_uncertain_or_oversized_content():
    from app.tool_repetition import FileVersions

    versions = FileVersions()
    args = {"file_path": "/a"}
    original = versions.observe("write_file", dict(args, content="AB"), False)
    assert original and versions.observe("read_file", args, False) == original
    edits = [dict(old_string="A", new_string="C"), dict(old_string="C", new_string="A")]
    assert versions.observe("batch_edit_file", dict(args, edits=edits), False) == original
    versions.observe("execute", {}, True)
    assert versions.observe("read_file", args, False) is None
    assert versions.observe("batch_edit_file", dict(args, edits=edits), False) is None
    versions.observe("write_file", dict(args, content="A" * 1000), False)
    assert versions.observe("edit_file", dict(args, old_string="A", new_string="B" * 1000, replace_all=True), False) is None
    assert not versions.files


@pytest.mark.parametrize("enabled", [True, False])
def test_repetition_tracks_validation_gaps_and_can_be_disabled(enabled):
    from app.run_timing import GraphTimings

    timings = GraphTimings()
    guard = ExecutionGuard(settings(tool_repeat_diagnostics=enabled), None, timings=timings)
    guard.progress.checked = dict(directory="/private", missing=["secret.md"])
    for i in range(12):
        guard.observe(dict(name="read_file", args=dict(file_path="/private/a", offset=i % 2)),
                      ToolMessage(content=f"secret{i % 2}", tool_call_id=str(i)))
    if not enabled:
        assert guard.monitor is None and not timings.rows
        return
    row, = timings.rows
    assert row[:3] == ("diagnostic", "tool.repetition", "warning")
    assert row[4]["distinct_read_results"] == 2 and row[4]["missing_count"] == 1
    assert row[4]["distinct_gap_sets"] == 1
    assert "secret" not in str(row) and "private" not in str(row)


def test_layout_failure_survives_rewrites_and_relative_command():
    guard = ExecutionGuard(settings(), None, active_skill_ids=["input-tv-evaluation"])
    root = "/workspace/tv-evaluation/招惹-01-10集"
    script = "/skills/input-tv-evaluation/scripts/build_report.py"
    build = dict(name="execute", args={"command": f"cd {root} && python3 -X utf8 {script} . 2>&1"})
    edit = dict(name="write_file", args={"file_path": root + "/parts/story_review.json"})
    for i in range(3):
        guard.observe(edit, ToolMessage(content="saved", tool_call_id=str(i)))
        assert guard.admit(build) is None
        guard.observe(build, ToolMessage(content=f"P5 内容溢出，高 {30-i}px，宽 0px，请精简 story_review.json",
                                         status="error", tool_call_id=str(i)))
    assert "三次" in guard.admit(build)
    assert "换一种方法" in guard.progress_context([], False)
    guard.observe(edit, ToolMessage(content="saved", tool_call_id="4"))
    assert guard.admit(build) is None
    guard.observe(build, ToolMessage(content="ok", tool_call_id="5"))
    assert not guard.progress.repair


def test_novel_parallel_inline_denials_allow_selection_then_delivery():
    from types import SimpleNamespace

    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    tools = [SimpleNamespace(name=name) for name in ("execute", "select_novel_scenes")]
    request = SimpleNamespace(system_message=None, tools=tools, tool_choice=None,
                              override=lambda **kw: SimpleNamespace(**kw))
    for i in range(2):
        blocked = dict(id=str(i), name="execute", args={"command": """python3 -c "json.dump(d,open('analysis.json','w'))" """})
        assert guard.blocked(blocked, guard.admit(blocked)).status == "error"
    assert not guard.reason and guard.denials == 0
    assert guard.prepare(request).tools == tools[1:]
    assert guard.prepare(request).tools == tools


def test_novel_selection_atomic_update(tmp_path):
    import subprocess
    from types import SimpleNamespace
    from app.sandbox.batch_edit import apply_selection, scene_selection_tool, apply_edits

    def execute(command):
        result = subprocess.run(command, shell=True, capture_output=True, text=True)
        return SimpleNamespace(exit_code=result.returncode, output=result.stdout + result.stderr)

    transport = SimpleNamespace(execute=execute)
    backend = SimpleNamespace(select_scenes=lambda path, ids: apply_selection(transport, path, ids))
    tool = scene_selection_tool(backend)
    path = tmp_path / "analysis.json"
    ids = [f"chunk_001:s{i:04d}" for i in range(50)]
    scenes = [dict(source_id=key, must_keep=i < 19, shoot_tip=str(i)) for i, key in enumerate(ids)]
    doc = dict(scenes=scenes, scene_takeaway="保留")
    path.write_text(json.dumps(doc))
    original = path.read_bytes()
    for invalid in (ids[:13], ids[:1] * 2, ["missing"]):
        assert "未写入" in tool.invoke(dict(file_path=str(path), source_ids=invalid))
        assert path.read_bytes() == original
    assert "精选 12 场" in tool.invoke(dict(file_path=str(path), source_ids=ids[-12:]))
    for scene in scenes:
        scene["must_keep"] = scene["source_id"] in ids[-12:]
    assert json.loads(path.read_text()) == doc
    result = apply_edits(transport, str(path), [dict(old_string="保留", new_string="更新")])
    assert result.occurrences == 1
