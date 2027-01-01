"""Exercise real file tools with a local sandbox transport and fake models."""

import asyncio
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
from deepagents.backends.protocol import SandboxBackendProtocol
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda

from app.runtime import AgentRuntime
from app.agent import AgentClient
from app.observability import run_context
from app.sandbox.backend import TencentSandboxBackend
from app.sandbox.subagents import SubagentWorkspaceBackend, material_paths
from app.subagents import SubagentWorker, _native_result
from sandbox_helpers import sandbox
from test_subagents import MemoryQueue, SCOPE, ToolModel, settings
from langgraph.checkpoint.memory import InMemorySaver


def workspace_for(sandbox, *, instructions="研究 `/workspace/input notes.md`", thread="chat", worker="worker"):
    queue = MemoryQueue()
    row = queue.enqueue({**SCOPE, "thread_id": thread, "sandbox_worker_id": worker}, "researcher", instructions)
    row = queue.claim(worker, 4)
    return SubagentWorkspaceBackend(sandbox.manager, row, worker, queue), queue, row


def test_scoped_file_access_parent_visibility_and_cancelled_lease(sandbox):
    backend, queue, row = workspace_for(sandbox)
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write("/workspace/input notes.md", "资料")
        handle.files.write("/workspace/private.md", "unassigned")
    assert not isinstance(backend, SandboxBackendProtocol)
    assert backend.read("/workspace/input notes.md").file_data["content"] == "资料"
    assert backend.read("/workspace/private.md").error
    assert backend.write("/workspace/input notes.md", "changed").error
    assert backend.write("/workspace/subtasks/sub_2/report.md", "changed").error
    assert backend.write(backend.directory + "/../sub_2/report.md", "changed").error
    assert backend.write("/etc/secret", "changed").error
    assert backend.read("/etc/passwd").error
    report = backend.directory + "/report.md"
    assert backend.write(report, "来源：资料\n结论：初稿").error is None
    assert backend.edit(report, "初稿", "成稿").error is None
    assert backend.glob("*.md").matches[0]["path"] == report
    assert backend.grep("成稿").matches
    assert backend.ls(backend.directory).entries[0]["path"] == report
    assert backend.inventory() == [{"path": report, "size_bytes": len("来源：资料\n结论：成稿".encode())}]
    parent = TencentSandboxBackend(sandbox.manager)
    config = {"configurable": {"sandbox_scope": backend.scope}}
    assert RunnableLambda(lambda _: parent.read(report)).invoke(None, config).file_data["content"].endswith("成稿")
    assert sandbox.provider.created == ["chat"]
    queue.rows[row["task_id"]]["status"] = "cancelling"
    assert backend.write(report, "late result").error
    assert backend.read(report).error


def test_directory_grants_and_symlink_escape_are_enforced(sandbox):
    backend, _, _ = workspace_for(sandbox, instructions="读取 /workspace/materials/ 和 /workspace/one.md 以及 /workspace/exact")
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write("/workspace/materials/deep/note.md", "permitted")
        handle.files.write("/workspace/private.md", "private")
        handle.files.write("/workspace/exact/note.md", "not a directory grant")
        own = handle.directory / backend.directory.removeprefix("/workspace/")
        own.mkdir(parents=True)
        (own / "link.md").symlink_to(handle.directory / "private.md")
    assert backend.read("/workspace/materials/deep/note.md").error is None
    assert backend.read("/workspace/materials-other/note.md").error
    assert backend.read("/workspace/one.md/other").error
    assert backend.read("/workspace/exact/note.md").error
    assert backend.ls("/workspace/exact").error
    assert backend.grep("grant", "/workspace/exact").error
    assert backend.glob("*.md", "/workspace/exact").error
    assert backend.read(backend.directory + "/link.md").error
    assert backend.write(backend.directory + "/link.md", "overwrite").error
    assert backend.grep("private").error
    assert backend.glob("**/*").error
    assert backend.download_files([backend.directory + "/link.md"])[0].error
    assert backend.upload_files([(backend.directory + "/link.md", b"overwrite")])[0].error
    assert handle.files.read("/workspace/private.md") == b"private"


def test_material_paths_preserve_quoted_names_and_directory_scope():
    assert material_paths("读取 `/workspace/a b.md`、/workspace/input/，参考 /workspace/a.json。") == (
        "/workspace/a b.md", "/workspace/input/", "/workspace/a.json",
    )


def test_material_paths_stop_at_chinese_parenthetical_notes():
    assert material_paths(
        "先读取 /workspace/changan/00-总纲与分集大纲.md（含全剧设定、人物表），"
        "再参考（/workspace/materials/）及 `/workspace/带空格 （原稿）.md`。"
    ) == (
        "/workspace/changan/00-总纲与分集大纲.md",
        "/workspace/materials/",
        "/workspace/带空格 （原稿）.md",
    )


def test_parenthetical_material_note_grants_exact_file_access(sandbox):
    path = "/workspace/changan/00-总纲与分集大纲.md"
    backend, _, _ = workspace_for(sandbox, instructions=f"必读输入：{path}（含全剧设定、人物表）")
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write(path, "全剧已确认设定")
        handle.files.write("/workspace/changan/private.md", "未分派的材料")
    assert backend.read(path).file_data["content"] == "全剧已确认设定"
    assert backend.read("/workspace/changan/private.md").error
    assert backend.write(path, "覆盖总纲").error


@pytest.mark.parametrize("agent_name", ["researcher", "reviewer", "general-purpose"])
def test_native_child_file_tools_write_to_sandbox_without_shell(sandbox, monkeypatch, agent_name):
    backend, _, _ = workspace_for(sandbox)
    target = backend.directory + "/report.md"
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {
            "file_path": target, "content": "完整成果和来源"}, "id": "write"}]),
        AIMessage(content="文件已完成"),
    ])
    runtime = AgentRuntime(settings(sandbox_enabled=True))
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    graph = runtime.get_subagent([], agent_name, workspace=backend)
    result = asyncio.run(graph.ainvoke({"messages": [{"role": "user", "content": "写报告"}]}))
    assert result["messages"][-1].text == "文件已完成"
    assert backend.read(target).file_data["content"] == "完整成果和来源"
    assert "write_file" in model.offered[-1]
    assert not {"execute", "task", "publish_sandbox_files", "delete"} & model.offered[-1]
    assert not runtime._subagents_by_skill_set


@pytest.mark.parametrize("agent_name", ["researcher", "reviewer"])
def test_readonly_child_reads_selected_skill_and_saves_review(sandbox, monkeypatch, agent_name):
    backend, _, _ = workspace_for(sandbox)
    skill_id = "input-script-evaluation"
    instruction_path = f"/skills/{skill_id}/SKILL.md"
    target = backend.directory + "/review.json"
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {
            "file_path": instruction_path}, "id": "rules"}]),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {
            "file_path": "/skills/ppt-generation/SKILL.md"}, "id": "hidden"}]),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {
            "file_path": target, "content": '{"role":"编剧","opinion":"有正文依据的独立评审"}'}, "id": "save"}]),
        AIMessage(content="评审已保存"),
    ])
    runtime = AgentRuntime(settings(sandbox_enabled=True,
        agent_filesystem_root=str(Path(__file__).resolve().parents[1])))
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)

    def generate_image(prompt: str) -> str:
        """Generate an image; unavailable to reviewers."""
        raise AssertionError("Read-only reviewers must not generate images")

    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [generate_image])
    graph = runtime.get_subagent([skill_id], agent_name, workspace=backend)
    result = asyncio.run(graph.ainvoke({"messages": [{"role": "user", "content": "按本席规则评审并保存 JSON"}]}))
    callbacks = {m.tool_call_id: m.text for m in result["messages"] if m.type == "tool"}
    assert "影谱剧本评估" in callbacks["rules"]
    assert "error" in callbacks["hidden"].lower() or "not found" in callbacks["hidden"].lower()
    assert json.loads(backend.read(target).file_data["content"])["role"] == "编剧"
    assert skill_id in model.received[0][0].text
    assert not {"generate_image", "execute", "task", "publish_sandbox_files", "delete"} & model.offered[-1]
    assert backend.write("/workspace/original.md", "overwrite").error


def test_worker_saves_full_response_and_returns_verified_file_paths(sandbox):
    backend, queue, row = workspace_for(sandbox)
    full_response = "有据可查的研究成果。" * 350

    class ChildGraph:
        async def astream(self, inputs, config, **kwargs):
            assert backend.directory in inputs["messages"][0]["content"]
            assert "不能安装依赖" in inputs["messages"][0]["content"]
            yield "updates", {"model": {"messages": [AIMessage(content=full_response)]}}

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda skills, name, workspace: ChildGraph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == "completed", finished["error"]
    payload = json.loads(_native_result(finished)["messages"][0].text)
    path = backend.directory + "/final_response.md"
    assert len(payload["result"]) < len(full_response)
    assert payload["files"] == [{"path": path, "size_bytes": len(full_response.encode())}]
    # The parent still reads it after the task's lease ends.
    with sandbox.manager.operation(backend.scope) as handle:
        assert handle.files.read(path).decode() == full_response


@pytest.mark.parametrize("failure", ["timeout", "error"])
def test_worker_returns_saved_chapters_on_failure_for_scoped_continuation(sandbox, failure):
    backend, queue, row = workspace_for(sandbox)
    chapter = backend.directory + "/01.md"
    content = "第一章完整正文，第二章尚未完成。"

    class ChildGraph:
        async def astream(self, inputs, config, **kwargs):
            saved = await backend.awrite(chapter, content)
            assert saved.error is None
            yield "updates", {"plan": {"todos": [
                {"content": "第一章", "status": "completed"},
                {"content": "第二章", "status": "in_progress"},
            ]}}
            if failure == "timeout":
                await asyncio.sleep(10)
            else:
                raise RuntimeError("后续章节生成失败")

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda skills, name, workspace: ChildGraph())
    worker = SubagentWorker(settings(sandbox_enabled=True, subagent_timeout_seconds=1), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    payload = json.loads(_native_result(finished)["messages"][0].text)
    assert payload["status"] == "failed"
    assert payload["result"] == ""
    assert payload["error"]
    if failure == "timeout":
        assert payload["error"] == "子任务执行超时"
    assert payload["files"] == [{"path": chapter, "size_bytes": len(content.encode())}]
    assert finished["todos"][0]["status"] == "completed"

    # A new task can reuse the verified partial output only with an explicit
    # input grant; it must write missing chapters to its own directory.
    continuation = queue.enqueue({**SCOPE, "sandbox_worker_id": "worker"}, "general-purpose",
                                 f"读取 `{chapter}`，只补写第二章")
    continuation = queue.claim("worker", 4)
    resumed = SubagentWorkspaceBackend(sandbox.manager, continuation, "worker", queue)
    assert resumed.read(chapter).file_data["content"] == content
    assert resumed.write(chapter, "覆盖已完成章节").error
    assert resumed.write(resumed.directory + "/02.md", "第二章完整正文").error is None


@pytest.mark.parametrize("inventory_failure", [None, PermissionError("上下文已失效"), RuntimeError("沙箱不可用")])
def test_failure_file_collection_preserves_original_error(sandbox, monkeypatch, inventory_failure):
    _, queue, row = workspace_for(sandbox)

    class ChildGraph:
        async def astream(self, *args, **kwargs):
            raise TimeoutError("原始超时")
            yield  # Keep the failing graph an async iterator.

    if inventory_failure is not None:
        def failed_inventory(self):
            raise inventory_failure
        monkeypatch.setattr(SubagentWorkspaceBackend, "inventory", failed_inventory)

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda skills, name, workspace: ChildGraph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == "failed"
    assert finished["error"] == "子任务执行超时"
    assert finished["files"] == []


def test_failed_task_does_not_recover_files_after_context_invalidation(sandbox, monkeypatch):
    backend, queue, row = workspace_for(sandbox)
    chapter = backend.directory + "/01.md"
    inventories = []
    original = SubagentWorkspaceBackend.inventory

    def checked_inventory(self):
        inventories.append(self.scope["task_id"])
        return original(self)

    monkeypatch.setattr(SubagentWorkspaceBackend, "inventory", checked_inventory)

    class ChildGraph:
        async def astream(self, *args, **kwargs):
            assert (await backend.awrite(chapter, "旧上下文成果")).error is None
            queue.rows[row["task_id"]]["status"] = "cancelling"
            raise RuntimeError("会话已重置")
            yield

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda skills, name, workspace: ChildGraph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    assert inventories == [row["task_id"]]
    assert queue.rows[row["task_id"]]["status"] == "cancelled"
    assert queue.rows[row["task_id"]]["files"] == []


def test_parallel_children_keep_outputs_separate_and_share_one_session(sandbox):
    queue = MemoryQueue()
    rows = [queue.enqueue({**SCOPE, "sandbox_worker_id": "worker"}, "general-purpose", f"任务{n}") for n in range(2)]
    rows = [queue.claim("worker", 4) for _ in rows]
    workspaces = [SubagentWorkspaceBackend(sandbox.manager, row, "worker", queue) for row in rows]

    async def run():
        results = await asyncio.gather(*(workspace.awrite(workspace.directory + "/draft.md", str(n))
                                         for n, workspace in enumerate(workspaces)))
        assert all(result.error is None for result in results)

    asyncio.run(run())
    assert sandbox.provider.created == ["chat"]
    for n, backend in enumerate(workspaces):
        assert backend.read(backend.directory + "/draft.md").file_data["content"] == str(n)
        assert backend.read(workspaces[1 - n].directory + "/draft.md").error


def test_async_cancellation_waits_for_inflight_file_operation(sandbox, monkeypatch):
    backend, _, _ = workspace_for(sandbox)
    started, release = threading.Event(), threading.Event()
    original = sandbox.provider.run

    def slow_run(*args, **kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(3)
        return original(*args, **kwargs)

    monkeypatch.setattr(sandbox.provider, "run", slow_run)

    async def run():
        operation = asyncio.create_task(backend.awrite(backend.directory + "/draft.md", "已写入"))
        assert await asyncio.to_thread(started.wait, 3)
        operation.cancel()
        await asyncio.sleep(0.01)
        assert not operation.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await operation

    asyncio.run(run())
    assert backend.read(backend.directory + "/draft.md").file_data["content"] == "已写入"


def test_parent_finish_cancels_sandbox_children_before_releasing_workspace():
    queue = MemoryQueue()
    worker = SubagentWorker(settings(sandbox_enabled=True), queue)
    row = queue.enqueue({**SCOPE, "sandbox_worker_id": worker.worker_id}, "general-purpose", "慢任务")
    queue.claim(worker.worker_id, 4)
    worker.sandbox_parents.add("parent")
    stopped = []

    async def run():
        async def child():
            try:
                await asyncio.sleep(10)
            finally:
                stopped.append(True)
        task = asyncio.create_task(child())
        worker.active[row["task_id"]] = task
        worker.parent_runs[row["task_id"]] = "parent"
        await asyncio.sleep(0)
        await worker.finish_parent("parent")
        assert task.done()
        assert stopped == [True]
        assert queue.rows[row["task_id"]]["status"] == "cancelled"

    asyncio.run(run())


@pytest.mark.parametrize("stream", [False, True])
def test_parent_dispatch_reads_child_document_and_synthesizes(sandbox, monkeypatch, stream):
    queue = MemoryQueue()
    config = settings(sandbox_enabled=True)
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = sandbox.manager
    target = "/workspace/subtasks/sub_1/research.md"
    parent = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "args": {
            "subagent_type": "researcher", "description": "根据 /workspace/input.md 研究，交付 research.md"}, "id": "delegate"}]),
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": target}, "id": "read-result"}]),
        AIMessage(content="已读取并验收研究文档，继续制作 PPT"),
    ])
    child = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {"file_path": "/workspace/input.md"}, "id": "read-input"}]),
        AIMessage(content="", tool_calls=[{"name": "write_file", "args": {"file_path": target, "content": "研究结论及来源"}, "id": "write-result"}]),
        AIMessage(content="研究完成，正文见 " + target),
    ])
    models = iter([parent, child])
    monkeypatch.setattr(runtime, "create_model", lambda: next(models))
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    monkeypatch.setattr("app.agent.runtime", runtime)
    monkeypatch.setattr("app.subagents.get_settings", lambda: config)
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.run_guard.get_run_guard", sandbox.guard)
    worker = SubagentWorker(config, queue, runtime)
    monkeypatch.setattr("app.subagents.subagent_worker", worker)
    scope = dict(user_id="alice", thread_id="chat", run_id="parent")
    with sandbox.manager.operation(scope) as handle:
        handle.files.write("/workspace/input.md", "输入资料")

    async def run():
        worker.start()
        try:
            with run_context(run_id="parent"):
                args = ([{"role": "user", "content": "研究并制作 PPT"}], "alice", "chat", 1, [])
                if stream:
                    events = [event async for event in AgentClient(config).astream_events(*args)]
                    assert "继续制作 PPT" in "".join(event["text"] for event in events if event["type"] == "text")
                else:
                    assert "继续制作 PPT" in (await AgentClient(config).ainvoke(*args))["message"]
            await worker.finish_parent("parent")
        finally:
            await worker.stop()

    asyncio.run(run())
    assert sandbox.provider.created == ["chat"]
    tools = [m for m in parent.received[-1] if m.type == "tool"]
    delegated = json.loads(next(m.text for m in tools if m.name == "task"))
    assert target in {file["path"] for file in delegated["files"]}
    assert any("研究结论及来源" in m.text for m in tools if m.name == "read_file")
    assert all("execute" not in offered for offered in child.offered)


def test_parallel_child_writes_share_one_instance(sandbox, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    first, queue, row = workspace_for(sandbox)
    queue.enqueue({**SCOPE, "thread_id": "chat", "sandbox_worker_id": "worker"}, "researcher", "write")
    second = SubagentWorkspaceBackend(sandbox.manager, queue.claim("worker", 4), "worker", queue)
    rendezvous = threading.Barrier(2, timeout=5)
    original = SubagentWorkspaceBackend._check_path

    def check(self, *args, **kwargs):
        rendezvous.wait()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(SubagentWorkspaceBackend, "_check_path", check)
    with ThreadPoolExecutor(2) as pool:
        writes = [pool.submit(child.write, child.directory + "/report.txt", "ok")
                  for child in (first, second)]
        for future in writes:
            assert not future.result().error
    assert sandbox.provider.created == ["chat"]


def test_parent_and_child_read_same_file_concurrently(sandbox, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from deepagents.backends.sandbox import BaseSandbox

    child, _, _ = workspace_for(sandbox)
    parent = TencentSandboxBackend(sandbox.manager)
    path = child.directory + "/report.txt"
    assert not child.write(path, "shared").error
    rendezvous = threading.Barrier(2, timeout=5)
    original = BaseSandbox.read

    def read(self, *args, **kwargs):
        rendezvous.wait()
        return original(self, *args, **kwargs)

    monkeypatch.setattr(BaseSandbox, "read", read)
    config = {"configurable": {"sandbox_scope": child.scope}}
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(child.read, path)
        second = pool.submit(RunnableLambda(lambda _: parent.read(path)).invoke, None, config)
        for future in (first, second):
            assert future.result().file_data["content"] == "shared"


@pytest.mark.parametrize("size", [20000, 20001])
def test_novel_worker_only_preloads_own_bounded_chunk(sandbox, size):
    sandbox.config.agent_filesystem_root = str(Path(__file__).resolve().parents[1])
    skill = "小说改编开发助手"
    source = "/workspace/novel-adaptation/chunks/chunk_001.txt"
    description = json.dumps({
        "version": 1, "delivery": "file", "objective": "提取情节点",
        "inputs": [{"path": source}, {"path": f"/skills/{skill}/references/chunk_extract_card.md"}],
        "outputs": [{"id": "chunk_001", "path": "chunk_001.json", "acceptance": ["JSON"]}],
    }, ensure_ascii=False)
    backend, queue, row = workspace_for(sandbox, instructions=description)
    row["active_skill_ids"] = [skill]
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write(source, "甲" * size)
        handle.files.write(source.replace("001", "002"), "其他块")
    received = []

    class ChildGraph:
        async def astream(self, inputs, config, **kwargs):
            received.extend(inputs["messages"])
            yield "updates", {"model": {"messages": [AIMessage(content="完成")]}}

    runtime = SimpleNamespace(get_sandbox_manager=lambda: sandbox.manager,
                              get_subagent=lambda *args, **kwargs: ChildGraph())
    worker = SubagentWorker(settings(sandbox_enabled=True), queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    assert received, queue.rows[row["task_id"]]["error"]
    assert len(received) == 2
    card = (Path(sandbox.config.agent_filesystem_root) / "skills" / skill /
            "references/chunk_extract_card.md").read_text()
    assert card.strip() in received[0]["content"]
    message = received[-1]["content"]
    assert message.startswith(description)
    assert "其他块" not in message
    assert message.count("甲") == (size if size <= 20000 else 0)
    assert row["instructions"] == description


def _edit(call_id, path, old, new, **options):
    return dict(id=call_id, name="edit_file",
                args=dict(file_path=path, old_string=old, new_string=new, **options))


def test_parent_batch_edit_stream_and_history(sandbox, monkeypatch):
    config = settings(sandbox_enabled=True, subagents_enabled=False)
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = sandbox.manager
    path = "/workspace/chunk_005.json"
    other = "/workspace/chunk_009.json"
    calls = [_edit("a", path, "甲", "乙"), _edit("b", other, "甲", "丁"),
             _edit("c", "/workspace/./chunk_005.json", "乙", "丙", replace_all=True),
             _edit("d", path, "丙丙", "完成")]
    model = ToolModel(responses=[AIMessage(content="", tool_calls=calls), AIMessage(content="完成")])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    monkeypatch.setattr("app.agent.runtime", runtime)
    scope = dict(user_id="alice", thread_id="chat", run_id="parent")
    with sandbox.manager.operation(scope) as handle:
        handle.files.write(path, json.dumps("甲乙", ensure_ascii=False))
        handle.files.write(other, json.dumps("甲", ensure_ascii=False))

    async def run():
        with run_context(run_id="parent"):
            args = ([{"role": "user", "content": "编辑文件"}], "alice", "chat", 1, [])
            return [event["message"] async for event in AgentClient(config).astream_events(*args)
                    if event["type"] == "trace"]

    trace = asyncio.run(run())
    for role in ("tool_call", "tool_callback"):
        assert sorted(m["content"][0]["tool_call_id"] for m in trace if m["role"] == role) == ["a", "b"]
    assert "batch_edit_file" not in model.offered[0]
    history = model.received[-1]
    assert [call["id"] for m in history if m.type == "ai" for call in m.tool_calls] == ["a", "b"]
    assert sorted(m.tool_call_id for m in history if m.type == "tool") == ["a", "b"]
    with sandbox.manager.operation(scope) as handle:
        assert json.loads(handle.files.read(path)) == "完成"
        assert json.loads(handle.files.read(other)) == "丁"


@pytest.mark.parametrize("missing", [False, True])
def test_child_batch_rollback_and_access_control(sandbox, monkeypatch, missing):
    backend, _, _ = workspace_for(sandbox)
    target = backend.directory + "/part.md"
    assert not backend.write(target, "甲乙乙").error
    calls = [_edit("one", target, "甲", "丙"), _edit("two", target, "无" if missing else "乙", "丁")]
    model = ToolModel(responses=[AIMessage(content="", tool_calls=calls), AIMessage(content="检查")])
    runtime = AgentRuntime(settings(sandbox_enabled=True))
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    graph = runtime.get_subagent([], "general-purpose", workspace=backend)
    result = asyncio.run(graph.ainvoke({"messages": [{"role": "user", "content": "修改"}]}))
    reply, = [m for m in result["messages"] if m.type == "tool"]
    assert reply.status == "error" and "第 2 项" in reply.text
    assert backend.download_files([target])[0].content.decode() == "甲乙乙"
    assert backend.batch_edit("/workspace/input notes.md", [calls[0]["args"]]).error


def test_mixed_file_mutations_keep_framework_protection():
    from app.sandbox.batch_edit import merge_edits
    from langchain.agents.middleware import ModelResponse
    path = "/workspace/output.md"
    calls = [_edit("a", path, "甲", "乙"), _edit("b", path, "乙", "丙"),
             dict(name="delete", id="c", args={"file_path": path})]
    message = AIMessage(content="", tool_calls=calls)
    response = merge_edits(ModelResponse(result=[message]))
    assert response.result[0] is message


def test_cancel_waits_for_batch_commit(sandbox, monkeypatch):
    from app.sandbox.batch_edit import batch_tool

    backend, _, _ = workspace_for(sandbox)
    target = backend.directory + "/part.md"
    assert not backend.write(target, "原稿").error
    started, release = threading.Event(), threading.Event()
    original = backend.batch_edit

    def slow_batch(*args):
        started.set()
        assert release.wait(3)
        return original(*args)

    monkeypatch.setattr(backend, "batch_edit", slow_batch)

    async def run():
        operation = asyncio.create_task(batch_tool(backend).ainvoke({
            "file_path": target, "edits": [{"old_string": "原", "new_string": "定"},
                                          {"old_string": "定稿", "new_string": "终稿"}]}))
        assert await asyncio.to_thread(started.wait, 3)
        operation.cancel()
        await asyncio.sleep(0.01)
        assert not operation.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await operation

    asyncio.run(run())
    assert backend.download_files([target])[0].content.decode() == "终稿"


@pytest.mark.parametrize("parent", [True, False])
def test_unchanged_edit_rejected_before_write(sandbox, parent, monkeypatch):
    from deepagents.backends.sandbox import BaseSandbox

    child, _, _ = workspace_for(sandbox)
    backend = TencentSandboxBackend(sandbox.manager) if parent else child
    target = child.directory + "/part.md"
    assert not child.write(target, "甲乙").error
    config = {"configurable": {"sandbox_scope": child.scope}}

    def invoke(action):
        return RunnableLambda(lambda _: action()).invoke(None, config)

    with monkeypatch.context() as patch:
        patch.setattr(BaseSandbox, "edit", lambda *args: pytest.fail("unexpected edit"))
        result = invoke(lambda: backend.edit(target, "甲", "甲", replace_all=True))
        assert "新旧文本完全一致" in result.error
    edits = [dict(old_string="甲", new_string="丙"), dict(old_string="乙", new_string="乙")]
    result = invoke(lambda: backend.batch_edit(target, edits))
    assert "第 2 项" in result.error and "整批未写入" in result.error
    assert child.download_files([target])[0].content.decode() == "甲乙"
    assert not invoke(lambda: backend.edit(target, "甲", "丙")).error
    assert child.download_files([target])[0].content.decode() == "丙乙"


def test_edit_audit_does_not_log_text():
    from app.run_timing import GraphTimings
    from app.subagents import _tool_log_summary

    timings = GraphTimings()
    same = dict(old_string="原始文本", new_string="原始文本")
    changed = dict(old_string="原始文本", new_string="修改文本")
    for name, args, key, expected in [
        ("edit_file", same, "old_equals_new", True),
        ("edit_file", changed, "old_equals_new", False),
        ("batch_edit_file", {"edits": [same, changed, same]}, "unchanged_edit_count", 2),
    ]:
        timings.on_tool_start({"name": name}, "", run_id="check", inputs=args)
        child = _tool_log_summary(dict(name=name, args=args, id="call"))
        for summary in (child, timings.tools["check"][1]):
            assert summary[key] == expected
            assert "原始文本" not in str(summary) and "修改文本" not in str(summary)


def test_upload_alias_and_repair_are_scoped_to_declared_files(sandbox):
    path = "/workspace/uploads/" + "a" * 64 + "/小说[source.org].txt"
    backend, _, _ = workspace_for(sandbox, instructions=f"原著文件路径：{path}。")
    assert backend.inputs == (path,)
    alias = "/workspace/.inputs/1"
    with sandbox.manager.operation(backend.scope) as handle:
        handle.files.write(path, "第八章")
    typo = path.replace("a" * 64, "a" * 18 + "5d008" + "a" * 46)
    for reference in (alias, typo, path.split("[")[0], typo.split("[")[0]):
        assert backend.read(reference).file_data["content"] == "第八章"
        assert backend.write(reference, "禁止").error
    assert backend.read(path.replace("a" * 64, "b" * 64)).error
    assert backend.grep("第八章", alias).matches
    assert backend.history_backend().read(alias).error
    assert path in backend.read("/workspace/uploads/").error
    assert backend.read("/workspace/uploads/../.inputs/1").error


def test_ambiguous_upload_requires_exact_reference(sandbox):
    first = "/workspace/uploads/" + "a" * 64 + "/小说[source.org].txt"
    second = first.replace("a" * 64, "a" * 63 + "b")
    backend, _, _ = workspace_for(sandbox, instructions=f"{first}，{second}")
    assert backend._path(first) == first
    assert backend._path("/workspace/.inputs/2") == second
    with pytest.raises(PermissionError):
        backend._path(first.replace("a" * 64, "a" * 65))


@pytest.mark.parametrize("suffix,valid,bad", [("json", '{"x":1}', '{"x":}'), ("py", "x=1", "x=")])
def test_structured_writes_and_edits_preserve_previous_content(sandbox, suffix, valid, bad):
    workspace, _, _ = workspace_for(sandbox)
    path = workspace.directory + "/draft." + suffix
    assert not workspace.write(path, valid).error
    assert "第 1 行" in workspace.write(path, bad).error
    assert "第 1 行" in workspace.edit(path, valid, bad).error
    assert workspace.download_files([path])[0].content.decode() == valid


def test_stream_recovers_clipped_write_with_only_accepted_events(sandbox, monkeypatch):
    config = settings(sandbox_enabled=True, subagents_enabled=False)
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = sandbox.manager
    path = "/workspace/fix.py"
    calls = [AIMessage(content="", tool_calls=[dict(id=str(i), name="write_file",
             args=dict(file_path=path, content="…[历史参数共2794字符，已缩略]"))]) for i in range(2)]
    calls.append(AIMessage(content="", tool_calls=[_edit("fix", path, "x=1", "x=2")]))
    model = ToolModel(responses=calls + [AIMessage(content="完成")])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    monkeypatch.setattr("app.agent.runtime", runtime)
    scope = dict(user_id="alice", thread_id="chat", run_id="parent")
    with sandbox.manager.operation(scope) as handle:
        handle.files.write(path, "x=1")

    async def run():
        with run_context(run_id="parent"):
            args = ([{"role": "user", "content": "修复"}], "alice", "chat", 1, [])
            return [event["message"] async for event in AgentClient(config).astream_events(*args)
                    if event["type"] == "trace"]

    trace = asyncio.run(run())
    starts = [m["content"][0] for m in trace if m["role"] == "tool_call"]
    ends = [m["content"][0] for m in trace if m["role"] == "tool_callback"]
    assert [r["tool_name"] for r in starts] == ["read_file", "edit_file"]
    assert [r["tool_call_id"] for r in starts] == [r["tool_call_id"] for r in ends]
    with sandbox.manager.operation(scope) as handle:
        assert handle.files.read(path) == b"x=2"
