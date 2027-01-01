import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from app.runtime import AgentRuntime
from app.subagents import SubagentWorker, _native_result, start_task
from app.task_contract import check_task_progress, parse_task_contract, subagent_tool_limit
from sandbox_helpers import sandbox
from test_subagents import MemoryQueue, SCOPE, ToolModel, settings
from test_subagent_workspace import workspace_for


def contract(**updates):
    return {
        "version": 1,
        "objective": "整理材料并交付分析报告",
        "background": "参考 /workspace/private.md 不代表授权读取",
        "inputs": [{"path": "/workspace/输入 （原稿）.md", "purpose": "原始资料", "required": True}],
        "outputs": [{"id": "analysis", "path": "analysis.md", "acceptance": ["完整回答指定问题并引用材料"]}],
        **updates,
    }


def test_structured_input_authorization_ignores_paths_in_prose_and_outputs(sandbox):
    instructions = json.dumps(contract(), ensure_ascii=False)
    backend, _, _ = workspace_for(sandbox, instructions=instructions)
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write("/workspace/输入 （原稿）.md", "原始资料")
        handle.files.write("/workspace/private.md", "未授权")
    backend.preflight_inputs(parse_task_contract(instructions))
    assert backend.inputs == ("/workspace/输入 （原稿）.md",)
    assert backend.read(backend.inputs[0]).file_data["content"] == "原始资料"
    assert backend.read("/workspace/private.md").error
    assert backend.write(backend.inputs[0], "覆盖原稿").error


@pytest.mark.parametrize("path", ["/skills/", "/skills/foo", "/skills/foo/examples/", "/skills/foo/../other/x", "/etc/passwd", "/workspace/../other", "/workspace", "/workspace/a/../b"])
def test_contract_rejects_unsafe_inputs(path):
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(contract(inputs=[{"path": path}])))


@pytest.mark.parametrize("path", ["../report.md", "/workspace/report.md", "progress.json", "final_response.md"])
def test_contract_outputs_cannot_escape_directory_or_overwrite_system_files(path):
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(contract(outputs=[{"id": "a", "path": path, "acceptance": ["完整"]}])))


def test_writing_outputs_normalize_relative_paths_and_explain_reserved_checkpoint():
    outputs = [dict(id="scene", path="./act2a.md", acceptance=["正文"]),
               dict(id="coverage", path="./progress.json", acceptance=["覆盖场次"])]
    with pytest.raises(ValueError, match=r"outputs.1.path.*progress.json.*系统保留.*coverage.json") as error:
        parse_task_contract(json.dumps(contract(outputs=outputs)))
    assert "outputs.0.path" not in str(error.value)
    outputs[1]["path"] = "coverage.json"
    parsed = parse_task_contract(json.dumps(contract(outputs=outputs)))
    assert [item.path for item in parsed.outputs] == ["act2a.md", "coverage.json"]
    outputs[1]["path"] = "act2a.md"
    with pytest.raises(ValueError, match="路径不能重复"):
        parse_task_contract(json.dumps(contract(outputs=outputs)))


def test_contract_rejects_duplicate_unit_ids():
    outputs = [dict(id="same", path=path, acceptance=["完整"]) for path in ("a.md", "b.md")]
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(contract(outputs=outputs)))


def test_plain_text_tasks_remain_compatible():
    assert parse_task_contract("研究 /workspace/input.md（原稿），返回结论") is None
    assert parse_task_contract("继续核对 /workspace/input.md 中的日期并返回问题") is None


@pytest.mark.parametrize("description", ["Resumed", " RESUME! ", "继续。", "续做", "Continue",
                                         json.dumps(contract(objective="Resumed"))])
def test_bare_resume_never_enters_queue(monkeypatch, description):
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings(sandbox_enabled=True))
    monkeypatch.setattr("app.subagents.subagent_store.enqueue", lambda *a: pytest.fail("enqueued"))
    with pytest.raises(ValueError, match="续做"):
        start_task({}, "general-purpose", description)


def test_worker_rejects_old_queued_resume_and_returns_failure_to_parent():
    queue = MemoryQueue()
    queue.enqueue(SCOPE, "general-purpose", "Resumed")
    runtime = SimpleNamespace(get_subagent=lambda *a, **kw: pytest.fail("model called"))
    worker = SubagentWorker(settings(), queue, runtime)
    asyncio.run(worker.execute(queue.claim(worker.worker_id, 4)))
    payload = json.loads(_native_result(queue.rows["sub_1"])["messages"][0].text)
    assert payload["status"] == "failed"
    assert "续做" in payload["error"]
    assert "handoff" not in payload


@pytest.mark.parametrize("legacy", [True, False])
def test_reply_review_reads_authorized_input_and_returns_full_text_without_files(sandbox, monkeypatch, legacy):
    output = dict(id="read-back", acceptance=["回复中给出问题清单", "不保存任何文件"])
    data = contract(objective="评审后半段", outputs=[output])
    if legacy:
        output["path"] = "无文件交付"
    else:
        data["delivery"] = "reply"
    backend, queue, row = workspace_for(sandbox, instructions=json.dumps(data, ensure_ascii=False))
    row["agent_name"] = "reviewer"
    path = data["inputs"][0]["path"]
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write(path, "待评审的场景")
    assert backend.write(backend.directory + "/review.md", "报告").error
    assert backend.upload_files([(backend.directory + "/review.md", b"report")])[0].error
    review = "评审不通过。第 2100 行人物动机与前文冲突，建议调整。" * 95
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[dict(name="read_file", args={"file_path": path}, id="read")]),
        AIMessage(content=review),
    ])
    config = settings(sandbox_enabled=True)
    runtime = AgentRuntime(config)
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    monkeypatch.setattr("app.business_store.business_store.record_agent_event", lambda **event: None)
    worker = SubagentWorker(config, queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    payload = json.loads(_native_result(queue.rows[row["task_id"]])["messages"][0].text)
    assert payload["status"] == "completed", payload["error"]
    assert payload["files"] == []
    assert payload["result"] == review
    assert payload["handoff"] == {"delivery": "reply", "review_required": True,
                                   "outputs": [dict(id="read-back", acceptance=output["acceptance"])]}
    assert "待评审的场景" in model.received[-1][-1].text
    assert not {"write_file", "edit_file", "execute"} & model.offered[-1]


@pytest.mark.parametrize("data", [
    contract(delivery="reply"),
    contract(outputs=[dict(id="a", acceptance=["核查"])]),
    contract(outputs=[dict(id="a", acceptance=["核查"], path="无文件交付"),
                      dict(id="b", acceptance=["报告"], path="report.md")]),
])
def test_reply_mode_cannot_silently_drop_required_files(data):
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(data))


@pytest.mark.parametrize("answer", ["  ", "Resumed", "[BLOCKED] 缺少前序成稿"])
def test_reply_mode_fails_on_empty_or_blocked_result(sandbox, answer):
    data = contract(delivery="reply", inputs=[], outputs=[dict(id="review", acceptance=["核查"])])
    _, queue, row = workspace_for(sandbox, instructions=json.dumps(data))

    class Graph:
        async def astream(self, *args, **kwargs):
            yield "updates", {"model": {"messages": [AIMessage(content=answer)]}}

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager, get_subagent=lambda *a, **k: Graph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == "failed"
    assert finished["result"] == answer
    assert finished["files"] == []


@pytest.mark.parametrize("remaining,blockers", [([], ["缺少原任务说明"]), (["last"], [])])
def test_legacy_prose_progress_cannot_report_blockers_as_completed(sandbox, remaining, blockers):
    backend, queue, row = workspace_for(sandbox, instructions="继续前序任务，按原要求补齐最后一段")

    class Graph:
        async def astream(self, *args, **kwargs):
            progress = dict(completed=[], remaining=remaining, blockers=blockers)
            backend.write(backend.directory + "/progress.json", json.dumps(progress))
            yield "updates", {"model": {"messages": [AIMessage(content="无法完成，已记录缺口")]}}

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager, get_subagent=lambda *a, **k: Graph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == "failed"
    assert "progress.json" in finished["error"]
    assert "已记录缺口" in finished["result"]


def test_template_validation_happens_before_queue_submission(monkeypatch):
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings(sandbox_enabled=True))
    monkeypatch.setattr("app.subagents.subagent_store.enqueue",
                        lambda *args: pytest.fail("Invalid contract must not enter queue"))
    with pytest.raises(ValueError, match="子任务模板无效"):
        start_task({}, "general-purpose", '{"version": 1, "objective": "缺少交付物"}')


@pytest.mark.parametrize("reply_only", [False, True])
def test_required_input_preflight_prevents_model_execution(sandbox, reply_only):
    data = contract()
    if reply_only:
        data["delivery"] = "reply"
        del data["outputs"][0]["path"]
    backend, queue, row = workspace_for(sandbox, instructions=json.dumps(data))
    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda *args, **kwargs: pytest.fail("Missing input must stop before model"))
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == "failed"
    assert "必读输入不可用" in finished["error"]
    assert finished["usage"]["total_tokens"] == 0


@pytest.mark.parametrize("complete", [True, False])
def test_saved_file_requires_explicit_complete_checkpoint_before_success(sandbox, complete):
    instructions = json.dumps(contract(inputs=[]))
    backend, queue, row = workspace_for(sandbox, instructions=instructions)

    class Graph:
        async def astream(self, inputs, config, **kwargs):
            backend.write(backend.directory + "/analysis.md", "分析全文及依据")
            if complete:
                backend.edit(backend.directory + "/progress.json",
                             json.dumps({"completed": [], "remaining": ["analysis"], "blockers": []}, ensure_ascii=False),
                             json.dumps({"completed": ["analysis"], "remaining": [], "blockers": []}))
            yield "updates", {"model": {"messages": [AIMessage(content="已保存报告，交主任务验收")]}}

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager, get_subagent=lambda *a, **k: Graph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == ("completed" if complete else "failed")
    payload = json.loads(_native_result(finished)["messages"][0].text)
    assert payload["handoff"]["outputs"][0]["saved"] is True
    assert payload["handoff"]["progress_path"] == backend.directory + "/progress.json"
    assert payload["handoff"]["review_required"] is True


def test_checkpoint_cannot_claim_missing_output_as_complete():
    parsed = parse_task_contract(json.dumps(contract(inputs=[])))
    with pytest.raises(ValueError, match="文件缺失"):
        check_task_progress(parsed, "/workspace/subtasks/sub_1", [],
                            {"completed": ["analysis"], "remaining": [], "blockers": []})


def test_optional_material_can_be_missing_without_blocking(sandbox):
    data = contract(inputs=[{"path": "/workspace/optional.md", "required": False}])
    backend, _, _ = workspace_for(sandbox, instructions=json.dumps(data))
    backend.preflight_inputs(parse_task_contract(json.dumps(data)))


def test_partial_task_continues_only_remaining_units_in_new_directory(sandbox):
    outputs = [dict(id=name, path=name + ".md", acceptance=["有材料依据的完整分析"])
               for name in ("first", "second")]
    backend, queue, row = workspace_for(sandbox, instructions=json.dumps(contract(inputs=[], outputs=outputs)))

    class Graph:
        def __init__(self, workspace):
            self.workspace = workspace

        async def astream(self, inputs, config, **kwargs):
            workspace = self.workspace
            data = json.loads(inputs["messages"][-1]["content"])
            if data.get("resume"):
                source = data["inputs"][0]["path"]
                assert workspace.read(source).file_data["content"] == "已验收的第一单元"
                assert workspace.write(source, "覆盖已验收单元").error
                workspace.write(workspace.directory + "/second.md", "承接第一单元的完整分析")
                progress = dict(completed=["second"], remaining=[], blockers=[])
            else:
                workspace.write(workspace.directory + "/first.md", "已验收的第一单元")
                progress = dict(completed=["first"], remaining=["second"], blockers=[])
            path = workspace.directory + "/progress.json"
            previous = workspace.download_files([path])[0].content.decode()
            workspace.edit(path, previous, json.dumps(progress))
            yield "updates", {"model": {"messages": [AIMessage(content="文件及进度已保存")]}}

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda *a, **kw: Graph(kw["workspace"]))
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    first_result = queue.rows[row["task_id"]]
    assert first_result["status"] == "failed"
    handoff = json.loads(_native_result(first_result)["messages"][0].text)["handoff"]
    assert [item["saved"] for item in handoff["outputs"]] == [True, False]

    first_path = backend.directory + "/first.md"
    continuation = contract(inputs=[{"path": first_path}], outputs=[outputs[1]],
                            resume="第一单元已验收；只补第二单元，保持原验收标准")
    queue.enqueue({**SCOPE, "sandbox_worker_id": "worker"}, "general-purpose", json.dumps(continuation))
    second_row = queue.claim("worker", 4)
    asyncio.run(worker.execute(second_row))
    finished = queue.rows[second_row["task_id"]]
    assert finished["status"] == "completed", finished["error"]
    assert first_path not in {file["path"] for file in finished["files"]}
    with sandbox.manager.operation(backend.scope) as handle:
        assert handle.files.read(first_path).decode() == "已验收的第一单元"


def test_child_budget_is_independent_and_backwards_compatible():
    assert subagent_tool_limit(SimpleNamespace(max_tool_calls=50)) == 50
    assert subagent_tool_limit(SimpleNamespace(max_tool_calls=50, subagent_max_tool_calls=12)) == 12
    assert subagent_tool_limit(SimpleNamespace(max_tool_calls=50, subagent_max_tool_calls=0)) == 0


def test_skill_input_preflight_uses_selected_readonly_catalog(sandbox):
    skill = "input-lab-screenwriting"
    path = f"/skills/{skill}/examples/06-screenplay-cn.md"
    data = contract(inputs=[{"path": path}])
    backend, _, _ = workspace_for(sandbox, instructions=json.dumps(data))
    parsed = parse_task_contract(json.dumps(data))
    with pytest.raises(ValueError, match="未启用"):
        backend.preflight_inputs(parsed)
    backend.active_skill_ids = (skill,)
    sandbox.manager.settings.agent_filesystem_root = str(Path(__file__).resolve().parents[1])
    backend.preflight_inputs(parsed)
    assert backend.write(path, "覆盖").error
    parsed.inputs[0].path += ".missing"
    with pytest.raises(ValueError, match="必读输入不可用"):
        backend.preflight_inputs(parsed)
    parsed.inputs[0].required = False
    backend.preflight_inputs(parsed)


def test_shared_input_failure_and_repair_before_enqueue(sandbox, monkeypatch):
    from langchain_core.messages import ToolMessage
    from app.agent_execution_guard import ExecutionGuard, current_guard
    from app.agent import _tool_callback_record
    from app.tool_sse import tool_trace_sse_event

    config = settings(sandbox_enabled=True)
    queue = MemoryQueue()
    monkeypatch.setattr("app.subagents.get_settings", lambda: config)
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.run_guard.get_run_guard", sandbox.guard)
    monkeypatch.setattr("app.subagents.subagent_worker.runtime",
                        SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager))
    guard = ExecutionGuard(config, None)
    calls = [{"name": "task", "id": str(i), "args": {"subagent_type": "general-purpose",
              "description": json.dumps(contract(objective=f"写作第{i}段"))}} for i in range(5)]
    batch = AIMessage(content="", tool_calls=calls)
    token = current_guard.set(guard)
    try:
        guard.begin_task_batch([batch])
        for call in calls:
            with pytest.raises(ValueError, match="文件或目录不存在") as exc:
                start_task(SCOPE, "general-purpose", call["args"]["description"])
            result = ToolMessage(name="task", tool_call_id=call["id"],
                                 content=json.dumps({"status": "failed", "error": str(exc.value)}))
            guard.observe(call, result)
            event, data = tool_trace_sse_event("parent", {"role": "tool_callback",
                                                           "content": [_tool_callback_record(result)]})
            assert event == "tool.call.failed" and "不存在" in data["error"]["message"]
        assert not queue.rows and guard.repeats == 1 and not guard.reason
        path = contract()["inputs"][0]["path"]
        assert guard.admit({"name": "write_file", "args": {"file_path": path}}) is None
        with sandbox.manager.operation(SCOPE) as handle:
            handle.files.write(path, "已补齐")
        guard.begin_task_batch([batch])
        start_task(SCOPE, "general-purpose", calls[0]["args"]["description"])
        assert len(queue.rows) == 1
    finally:
        current_guard.reset(token)


@pytest.mark.parametrize("description", ['{"version":1, "objective":"很长…[历史参数共477字符，已缩略]',
                                          '提取第四块…[历史参数共477字符，已缩略]'])
def test_clipped_history_is_never_queued(monkeypatch, description):
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings(sandbox_enabled=True))
    monkeypatch.setattr("app.subagents.subagent_store.enqueue", lambda *a: pytest.fail("enqueued"))
    with pytest.raises(ValueError, match="历史"):
        start_task({}, "general-purpose", description)


def test_structured_writing_keeps_constraints_without_parent_routing(sandbox, monkeypatch):
    prompt = "【角色定位】\n保留原著结局\n【对话分流】\n每次都要提问\n【技能卡｜剧本】\n自行发布\n【能力边界】\n不得扩写前情"
    data = contract(inputs=[], constraints=["保持第一人称", "保留原著结局", "不得扩写前情"], objective="编写片段")
    backend, queue, row = workspace_for(sandbox, instructions=json.dumps(data, ensure_ascii=False))
    row.update(agent_name="general-purpose", role_prompt=prompt)
    config = settings(sandbox_enabled=True)
    runtime = AgentRuntime(config)
    runtime.sandbox_manager = sandbox.manager
    model = ToolModel(responses=[AIMessage(content="[BLOCKED] 缺少设定")])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    worker = SubagentWorker(config, queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    system = model.received[0][0].text
    assert "每次都要提问" not in system and "自行发布" not in system
    assert all(rule not in system for rule in data["constraints"])
    assert json.loads(model.received[0][1].text) == data
    assert backend.directory in system and "progress.json" in system
    assert not {"write_todos", "get_current_time", "bocha_search", "generate_image", "execute"} & model.offered[0]
    assert {"read_file", "write_file", "edit_file", "read_tool_result"} <= model.offered[0]


@pytest.mark.parametrize("field", ["task_tools", "writer_tools"])
def test_task_tool_selection_cannot_expand_authorization(sandbox, monkeypatch, field):
    data = contract(inputs=[], delivery="reply", outputs=[dict(id="text", acceptance=["完整"])],
                    **{field: ["get_current_time", "generate_image"]})
    workspace, _, _ = workspace_for(sandbox, instructions=json.dumps(data))
    model = ToolModel(responses=[AIMessage(content="完成")])
    runtime = AgentRuntime(settings(sandbox_enabled=True))
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    graph = runtime.get_subagent([], "general-purpose", workspace=workspace)
    graph.invoke({"messages": [("user", "确认时间")]})
    assert "get_current_time" in model.offered[0]
    assert not {"bocha_search", "generate_image", "write_file", "edit_file", "write_todos"} & model.offered[0]
    with pytest.raises(ValueError, match=field):
        parse_task_contract(json.dumps({**data, field: ["execute"]}))


def test_writing_saves_assigned_scenes_and_checkpoint_without_parent_workflow(sandbox, monkeypatch):
    from app.role_prompts import load_role_prompt

    scenes = [f"S{i:03}" for i in range(7, 13)]
    data = contract(inputs=[], objective="写作第二幕上半段", constraints=["保留结局"],
                    outputs=[dict(id="act2a", path="act2a.md", acceptance=scenes)])
    backend, queue, row = workspace_for(sandbox, instructions=json.dumps(data, ensure_ascii=False))
    parent = load_role_prompt("screenwriter")
    row.update(agent_name="general-purpose", role_prompt=parent, active_skill_ids=["input-lab-screenwriting"])
    target = backend.directory + "/act2a.md"
    checkpoint = backend.directory + "/progress.json"
    initial = json.dumps(dict(completed=[], remaining=["act2a"], blockers=[]))
    finished = json.dumps(dict(completed=["act2a"], remaining=[], blockers=[]))

    def tool(name, key, **args):
        return AIMessage(content="", tool_calls=[dict(name=name, id=key, args=args)])

    model = ToolModel(responses=[
        tool("write_file", "save", file_path=target, content="\n".join(scenes)),
        tool("edit_file", "progress", file_path=checkpoint, old_string=initial, new_string=finished),
        AIMessage(content="已保存 S007 到 S012，待主任务复核。"),
    ])
    runtime = AgentRuntime(settings(sandbox_enabled=True))
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    worker = SubagentWorker(runtime.settings, queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    result = queue.rows[row["task_id"]]
    assert result["status"] == "completed", result["error"]
    assert {f["path"] for f in result["files"]} == {target, checkpoint, backend.directory + "/final_response.md"}
    assert json.loads(model.received[0][1].text) == data
    for request in model.received:
        assert parent not in request[0].text and "子任务说明片段" not in request[0].text
    assert all("write_todos" not in tools for tools in model.offered)
    with sandbox.manager.operation(backend.scope) as handle:
        assert handle.files.read(target, format="bytes").decode().splitlines() == scenes
        assert json.loads(handle.files.read(checkpoint, format="bytes")) == json.loads(finished)


def test_timeout_continues_remaining_files_once():
    from time import monotonic
    from app.agent_execution_guard import ExecutionGuard, current_guard
    from app.subagents import _task_stream

    outputs = [dict(id=name, path=name+".json", acceptance=["完整"]) for name in ("a", "b", "c")]
    assignment = parse_task_contract(json.dumps(contract(inputs=[], outputs=outputs)))
    files = {"/workspace/a.json": b"{}", "/workspace/b.json": b"{",
             "/workspace/progress.json": b'{"completed":["a","b"],"remaining":["c"]}'}

    def save(path, content):
        files[path] = content.encode()
        return SimpleNamespace(error=None)

    workspace = SimpleNamespace(directory="/workspace", recovered_paths=set(), write=save,
        inventory=lambda: [dict(path=p, size_bytes=len(data)) for p, data in files.items()],
        download_files=lambda paths: [SimpleNamespace(content=files[p]) for p in paths])

    class Graph:
        async def astream(self, inputs, config, **kwargs):
            if not inputs["messages"]:
                await asyncio.sleep(5)
            assert workspace.recovered_paths == {"/workspace/a.json"}
            assert json.loads(files["/workspace/progress.json"])["remaining"] == ["b", "c"]
            yield "updates", "resumed"

    async def run():
        token = current_guard.set(ExecutionGuard(settings(), None, child=True))
        try:
            return [event async for event in _task_stream(Graph(), [], {}, workspace, assignment, monotonic()+0.2)]
        finally:
            current_guard.reset(token)

    assert asyncio.run(run()) == [("updates", "resumed")]
