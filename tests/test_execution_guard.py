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
            events = [event async for event in client.astream_events(*args)]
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
        refusal = guard.admit(dict(name="task", args=dict(description=description, subagent_type="writer")))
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
    task = dict(name="task", id="first", args={"description": "写第一章", "subagent_type": "writer"})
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
def test_dsml_retries_once_without_executing_text(monkeypatch, stream, recover):
    from app.errors import AppError

    config = settings()
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    leaked = '<｜DSML｜ calls>\n<｜DSML｜ invoke name="execute">bad</｜DSML｜ calls>'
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
    assert len(model.received) == 2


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
    assert len(attempts) == 2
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
        return guard.admit(dict(name="task", args=dict(description=description, subagent_type="writer")))

    for chunk in range(1, 6):
        assert dispatch(chunk, 0) is None
    assert dispatch(4, 1) is None
    assert "返工上限" in dispatch(4, 2)
    assert dispatch(5, 1) is None
