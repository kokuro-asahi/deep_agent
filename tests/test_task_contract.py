import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from app.subagents import SubagentWorker, _native_result, start_task
from app.sandbox.subagents import SubagentWorkspaceBackend
from app.task_contract import check_task_progress, parse_task_contract, subagent_tool_limit
from sandbox_helpers import sandbox
from test_subagents import SCOPE, settings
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


@pytest.mark.parametrize("path", ["/etc/passwd", "/workspace/../other", "/workspace", "/workspace/a/../b"])
def test_contract_rejects_unsafe_inputs(path):
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(contract(inputs=[{"path": path}])))


@pytest.mark.parametrize("path", ["../report.md", "/workspace/report.md", "progress.json", "final_response.md"])
def test_contract_outputs_cannot_escape_directory_or_overwrite_system_files(path):
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(contract(outputs=[{"id": "a", "path": path, "acceptance": ["完整"]}])))


def test_contract_rejects_duplicate_unit_ids():
    outputs = [dict(id="same", path=path, acceptance=["完整"]) for path in ("a.md", "b.md")]
    with pytest.raises(ValueError, match="子任务模板无效"):
        parse_task_contract(json.dumps(contract(outputs=outputs)))


def test_plain_text_tasks_remain_compatible():
    assert parse_task_contract("研究 /workspace/input.md（原稿），返回结论") is None


def test_template_validation_happens_before_queue_submission(monkeypatch):
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings(sandbox_enabled=True))
    monkeypatch.setattr("app.subagents.subagent_store.enqueue",
                        lambda *args: pytest.fail("Invalid contract must not enter queue"))
    with pytest.raises(ValueError, match="子任务模板无效"):
        start_task({}, "writer", '{"version": 1, "objective": "缺少交付物"}')


def test_required_input_preflight_prevents_model_execution(sandbox):
    backend, queue, row = workspace_for(sandbox, instructions=json.dumps(contract()))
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
    queue.enqueue({**SCOPE, "sandbox_worker_id": "worker"}, "writer", json.dumps(continuation), 32)
    second_row = queue.claim("worker")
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
