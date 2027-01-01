import asyncio
import json
from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agent import AgentClient
from app.auth import get_current_user
from app.business_store import business_store
from app.config import Settings
from app.main import create_app
from app.runtime import AgentRuntime
from app.schemas import CurrentUser
from app.subagents import CONTROL_TOOLS, SUBAGENTS, SubagentWorker, load_subagent_prompt


class MemoryQueue:
    def __init__(self):
        self.rows = {}

    def enqueue(self, scope, agent_name, instructions):
        task_id = f"sub_{len(self.rows) + 1}"
        row = {**scope, "parent_run_id": scope.get("run_id"), "task_id": task_id, "agent_name": agent_name, "instructions": instructions,
               "status": "pending", "result": "", "error": "", "todos": [], "usage": {}, "artifacts": [], "files": []}
        self.rows[task_id] = row
        return deepcopy(row)

    def claim(self, worker_id, concurrency):
        for row in self.rows.values():
            if row["status"] == "pending" and row.get("sandbox_worker_id", worker_id) == worker_id:
                if sum(t["user_id"] == row["user_id"] and t["status"] in {"running", "cancelling"}
                       for t in self.rows.values()) >= concurrency:
                    continue
                row.update(status="running", worker_id=worker_id)
                return deepcopy(row)

    def heartbeat(self, worker_id, live_ids):
        return [deepcopy(row) for row in self.rows.values() if row["task_id"] in live_ids and row.get("worker_id") == worker_id
                and row["status"] in {"running", "cancelling"}]

    def progress(self, task_id, worker_id, progress, todos, usage):
        self.rows[task_id].update(progress=progress, todos=deepcopy(todos), usage=deepcopy(usage))

    def save_monitor(self, task_id, worker_id, snapshot):
        if self.rows[task_id]["status"] == "running":
            self.rows[task_id]["monitor"] = snapshot

    def finish(self, task_id, worker_id, status, result="", error="", usage=None, artifacts=None, files=None, monitor=None):
        row = self.rows[task_id]
        row.update(monitor=monitor, status="cancelled" if row["status"] == "cancelling" else status,
                   result=result, error=error, usage=deepcopy(usage), artifacts=deepcopy(artifacts), files=deepcopy(files or []))

    def check_workspace_access(self, scope):
        row = self.rows.get(scope["task_id"], {})
        if (row.get("status") != "running" or row.get("worker_id") != scope["worker_id"]
                or row.get("sandbox_worker_id") != scope["worker_id"]
                or row.get("parent_run_id") != scope["run_id"]
                or any(row.get(key) != scope[key] for key in ("user_id", "thread_id", "context_version"))):
            raise PermissionError("子任务已停止或无权访问")

    def stop_sandbox_parent(self, run_id, worker_id):
        for row in self.rows.values():
            if row.get("parent_run_id") == run_id and row.get("sandbox_worker_id") == worker_id:
                if row["status"] in {"pending", "running"}:
                    row["status"] = "cancelled" if row["status"] == "pending" else "cancelling"

    def finish_sandbox_parent(self, run_id, worker_id):
        for row in self.rows.values():
            if (row.get("parent_run_id") == run_id and row.get("sandbox_worker_id") == worker_id
                    and row["status"] == "cancelling"):
                row.update(status="cancelled", result="", error="", files=[])

    def get(self, user_id, thread_id, context_version, task_id):
        row = self.rows.get(task_id)
        if row and (row["user_id"], row["thread_id"], row["context_version"]) == (user_id, thread_id, context_version):
            return deepcopy(row)

    def list(self, user_id, thread_id, context_version):
        return [deepcopy(row) for key in self.rows if (row := self.get(user_id, thread_id, context_version, key))]

class ToolModel(FakeMessagesListChatModel):
    offered: list = Field(default_factory=list)
    received: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.offered.append({tool.name for tool in tools})
        return self

    def _generate(self, messages, *args, **kwargs):
        self.received.append(list(messages))
        return super()._generate(messages, *args, **kwargs)


def settings(**overrides):
    source = Settings()
    return SimpleNamespace(**{**{key: getattr(source, key) for key in dir(source) if not key.startswith("_")},
                              "agent_backend": "deepagents", "subagents_enabled": True, "max_tool_calls": 20, "sandbox_enabled": False,
                              **overrides})


SCOPE = {"user_id": "alice", "thread_id": "chat", "context_version": 1, "run_id": "parent",
         "active_skill_ids": [], "role_prompt": "沿用角色约束"}


@pytest.mark.parametrize("queued_role", ["general-purpose", "writer"])
def test_worker_ignores_legacy_parent_role_and_keeps_task_requirements(queued_role):
    assert "writer" not in SUBAGENTS
    queue = MemoryQueue()
    task = "仅整理第一章的人物关系，每条附原文依据。"
    queue.enqueue(SCOPE, queued_role, task)
    received = []

    class ChildGraph:
        async def astream(self, inputs, config, **kwargs):
            received.extend(inputs["messages"])
            yield "updates", {"model": {"messages": [AIMessage(content="完成")]}}

    def get_subagent(skills, name):
        assert name == "general-purpose"
        return ChildGraph()

    worker = SubagentWorker(settings(), queue, SimpleNamespace(get_subagent=get_subagent))
    asyncio.run(worker.execute(queue.claim(worker.worker_id, 1)))
    system, user = received
    assert system["role"] == "system"
    assert load_subagent_prompt("general-purpose") in system["content"]
    assert SCOPE["role_prompt"] not in system["content"]
    assert user == {"role": "user", "content": task}


def test_tool_identity_is_injected_and_never_model_supplied():
    for tool in CONTROL_TOOLS:
        schema = convert_to_openai_tool(tool)["function"]["parameters"]
        assert not ({"user_id", "thread_id", "runtime", "active_skill_ids"} & schema["properties"].keys())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("task_count", [2, 4])
def test_parent_dispatches_parallel_tasks_waits_and_synthesizes(monkeypatch, stream, task_count):
    queue = MemoryQueue()
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings())
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    descriptions = ["研究甲", "撰写乙", "撰写丙", "撰写丁"][:task_count]
    calls = [{"name": "task", "args": {"subagent_type": "researcher" if index == 0 else "general-purpose",
              "description": description}, "id": chr(ord("a") + index)}
             for index, description in enumerate(descriptions)]
    parent_model = ToolModel(responses=[
        AIMessage(content="", tool_calls=calls),
        AIMessage(content="汇总：甲与乙已完成"),
    ])
    config = settings(subagent_concurrency=task_count)
    parent_runtime = AgentRuntime(config)
    parent_runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(parent_runtime, "create_model", lambda: parent_model)
    monkeypatch.setattr("app.agent.runtime", parent_runtime)
    started, peak = [], [0]

    class ChildGraph:
        async def astream(self, inputs, config, **kwargs):
            assert "沿用角色约束" not in str(inputs["messages"])
            started.append(inputs["messages"][-1]["content"])
            peak[0] = max(peak[0], len(started))
            while len(started) < task_count:
                await asyncio.sleep(0.01)
            yield "updates", {"model": {"messages": [AIMessage(content="成果：" + inputs["messages"][-1]["content"])]}}

    worker = SubagentWorker(config, queue, SimpleNamespace(get_subagent=lambda skills, name: ChildGraph()))

    async def run():
        worker.start()
        try:
            client = AgentClient(settings())
            messages = [{"role": "system", "content": "沿用角色约束"}, {"role": "user", "content": "并行处理并汇总"}]
            if stream:
                async with asyncio.timeout(5):
                    events = [event async for event in client.astream_events(messages, "alice", "chat", 1, [])]
                result = {"message": "".join(event["text"] for event in events if event["type"] == "text"),
                          "trace_messages": [event["message"] for event in events if event["type"] == "trace"]}
            else:
                result = await asyncio.wait_for(client.ainvoke(messages, "alice", "chat", 1, []), 5)
            assert result["message"] == "汇总：甲与乙已完成"
            callbacks = [m for m in result["trace_messages"] if m["role"] == "tool_callback"]
            assert len(callbacks) == task_count
            collected = [message for message in parent_model.received[-1] if message.type == "tool"]
            assert len(collected) == task_count
            assert {json.loads(message.content)["result"] for message in collected} == {"成果：" + text for text in descriptions}
            system_text = "\n".join(message.text for message in parent_model.received[0] if message.type == "system")
            assert "沿用角色约束" in system_text
            assert f"子任务并发上限为 {task_count}" in system_text
            assert [message.text for message in parent_model.received[-1] if message.type == "human"] == ["并行处理并汇总"]
            assert all(row["status"] == "completed" and row["result"].startswith("成果") for row in queue.rows.values())
        finally:
            await worker.stop()

    asyncio.run(run())
    assert peak[0] == task_count
    assert all("task" in tools and "start_async_task" not in tools for tools in parent_model.offered)
    assert {row["tool_call_id"] for row in queue.rows.values()} == {call["id"] for call in calls}
    assert all(row["active_skill_ids"] == [] and "role_prompt" not in row for row in queue.rows.values())


def test_worker_stops_invalidated_task_while_other_task_completes():
    queue = MemoryQueue()
    first = queue.enqueue(SCOPE, "researcher", "过期上下文任务")
    queue.enqueue(SCOPE, "general-purpose", "继续我")

    class ChildGraph:
        async def astream(self, inputs, config, **kwargs):
            if inputs["messages"][-1]["content"] == "过期上下文任务":
                await asyncio.sleep(10)
            yield "updates", {"model": {"messages": [AIMessage(content="另一个任务完成")]}}

    worker = SubagentWorker(settings(subagent_concurrency=2), queue, SimpleNamespace(get_subagent=lambda skills, name: ChildGraph()))

    async def run():
        worker.start()
        try:
            async with asyncio.timeout(3):
                while queue.rows[first["task_id"]]["status"] != "running":
                    await asyncio.sleep(0.01)
                queue.rows[first["task_id"]]["status"] = "cancelling"
                while queue.rows[first["task_id"]]["status"] != "cancelled":
                    await asyncio.sleep(0.01)
            assert queue.rows["sub_2"]["status"] == "completed"
            assert queue.rows["sub_1"]["result"] == ""
        finally:
            await worker.stop()

    asyncio.run(run())


def test_native_task_context_invalidation_returns_terminal_result_to_parent(monkeypatch):
    queue = MemoryQueue()
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings())
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "args": {
            "subagent_type": "general-purpose", "description": "旧上下文任务"}, "id": "stale-context"}]),
        AIMessage(content="旧上下文任务已停止"),
    ])
    runtime = AgentRuntime(settings())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.agent.runtime", runtime)

    class SlowGraph:
        async def astream(self, *args, **kwargs):
            await asyncio.sleep(10)
            yield "updates", {"model": {"messages": [AIMessage(content="不应出现")]}}

    worker = SubagentWorker(settings(), queue, SimpleNamespace(get_subagent=lambda skills, name: SlowGraph()))

    async def run():
        worker.start()
        try:
            async with asyncio.timeout(5):
                parent = asyncio.create_task(AgentClient(settings()).ainvoke(
                    [{"role": "user", "content": "执行任务"}], "alice", "chat", 1, []))
                while not queue.rows or queue.rows["sub_1"]["status"] != "running":
                    await asyncio.sleep(0.01)
                queue.rows["sub_1"]["status"] = "cancelling"
                result = await parent
                assert result["message"] == "旧上下文任务已停止"
                returned = next(message for message in model.received[-1] if message.type == "tool")
                assert json.loads(returned.content)["status"] == "cancelled"
        finally:
            await worker.stop()

    asyncio.run(run())


def test_dependent_native_tasks_start_after_previous_result_returns(monkeypatch):
    queue = MemoryQueue()
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings())
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "args": {"subagent_type": "general-purpose", "description": "写作"}, "id": "draft"}]),
        AIMessage(content="", tool_calls=[{"name": "task", "args": {"subagent_type": "reviewer", "description": "检查实际草稿：成稿"}, "id": "review"}]),
        AIMessage(content="完整成稿与评审已汇总"),
    ])
    runtime = AgentRuntime(settings())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.agent.runtime", runtime)
    order = []

    class Graph:
        def __init__(self, name):
            self.name = name

        async def astream(self, inputs, *args, **kwargs):
            order.append(self.name)
            if self.name == "reviewer":
                assert queue.rows["sub_1"]["status"] == "completed"
                assert "成稿" in inputs["messages"][-1]["content"]
            yield "updates", {"model": {"messages": [AIMessage(content="成稿" if self.name == "general-purpose" else "检查通过")]}}

    worker = SubagentWorker(settings(), queue, SimpleNamespace(get_subagent=lambda skills, name: Graph(name)))

    async def run():
        worker.start()
        try:
            result = await asyncio.wait_for(AgentClient(settings()).ainvoke(
                [{"role": "user", "content": "创作并检查剧本"}], "alice", "chat", 1, []), 5)
            assert result["message"] == "完整成稿与评审已汇总"
        finally:
            await worker.stop()

    asyncio.run(run())
    assert order == ["general-purpose", "reviewer"]


def test_worker_reports_timeout_and_preserves_progress():
    queue = MemoryQueue()
    row = queue.enqueue(SCOPE, "general-purpose", "慢任务")
    queue.claim("worker", 4)

    class SlowGraph:
        async def astream(self, *args, **kwargs):
            yield "updates", {"tools": {"todos": [{"content": "正在写作", "status": "in_progress"}]}}
            await asyncio.sleep(5)

    worker = SubagentWorker(settings(subagent_timeout_seconds=0.05), queue,
                            SimpleNamespace(get_subagent=lambda skills, name: SlowGraph()))
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    assert queue.rows[row["task_id"]]["status"] == "failed"
    assert queue.rows[row["task_id"]]["error"] == "子任务执行超时"
    assert queue.rows[row["task_id"]]["todos"][0]["status"] == "in_progress"


def test_child_graph_uses_async_native_deepagents_without_recursive_delegation(monkeypatch):
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    model = ToolModel(responses=[AIMessage(content="原生子 agent 成果")])
    runtime = AgentRuntime(settings())
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    graph = runtime.get_subagent([])

    async def run():
        result = await graph.ainvoke({"messages": [{"role": "system", "content": "角色"}, {"role": "user", "content": "任务"}]})
        assert result["messages"][-1].content == "原生子 agent 成果"

    asyncio.run(run())
    assert all("task" not in tools and "start_async_task" not in tools for tools in model.offered)


@pytest.mark.parametrize("agent_name", ["researcher", "reviewer", "general-purpose"])
def test_child_tool_sets_follow_role_and_selected_skills(monkeypatch, agent_name):
    def bocha_search(query: str) -> str:
        """Read-only search."""
        return "source"

    def generate_image(prompt: str) -> str:
        """Generate an image."""
        return "image"

    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [bocha_search, generate_image])
    model = ToolModel(responses=[AIMessage(content="完成")])
    runtime = AgentRuntime(settings())
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    graph = runtime.get_subagent([], agent_name)
    asyncio.run(graph.ainvoke({"messages": [{"role": "user", "content": "执行任务"}]}))
    offered = model.offered[-1]
    assert "task" not in offered and "bocha_search" in offered
    if agent_name == "general-purpose":
        assert "generate_image" in offered
    else:
        assert not {"generate_image", "write_file", "edit_file", "execute"} & offered


def test_invalid_delegation_is_returned_to_parent_as_recoverable_tool_error(monkeypatch):
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings())
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "task", "args": {
            "subagent_type": "missing", "description": "任务"}, "id": "invalid"}]),
        AIMessage(content="分派未成功，可以更换执行类型"),
    ])
    runtime = AgentRuntime(settings())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.agent.runtime", runtime)
    result = asyncio.run(AgentClient(settings()).ainvoke([{"role": "user", "content": "任务"}], "alice", "chat", 1, []))
    assert result["message"] == "分派未成功，可以更换执行类型"
    callback = next(m for m in result["trace_messages"] if m["role"] == "tool_callback")
    assert "does not exist" in callback["content"][0]["result"]["content"]


@pytest.fixture
def api_client(monkeypatch):
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(user_id="alice", username="alice", access_level=1, is_admin=False)
    monkeypatch.setattr(business_store, "start_api_request_log", lambda **kwargs: None)
    monkeypatch.setattr(business_store, "complete_api_request_log", lambda **kwargs: None)
    client = TestClient(app)
    yield client
    client.close()


def test_api_scopes_tasks_to_authenticated_thread_and_context(api_client, monkeypatch):
    queue = MemoryQueue()
    queue.enqueue(SCOPE, "general-purpose", "我的任务")
    queue.enqueue({**SCOPE, "user_id": "bob"}, "general-purpose", "别人的任务")
    queue.enqueue({**SCOPE, "context_version": 2}, "general-purpose", "另一个上下文")
    monkeypatch.setattr("app.api.subagents.subagent_store", queue)
    monkeypatch.setattr(business_store, "get_thread", lambda user, thread: {"context_version": 1} if (user, thread) == ("alice", "chat") else None)
    response = api_client.get("/_ui/v1/threads/chat/subtasks")
    assert response.status_code == 200
    tasks = response.json()["tasks"]
    assert [task["instructions"] for task in tasks] == ["我的任务"]
    assert not ({"user_id", "role_prompt", "active_skill_ids", "worker_id"} & tasks[0].keys())
    assert api_client.get("/_ui/v1/threads/other/subtasks").status_code == 404
    assert api_client.post("/_ui/v1/threads/chat/subtasks", json={"instructions": "任务", "user_id": "bob"}).status_code == 405


def test_api_requires_authentication():
    client = TestClient(create_app())
    try:
        assert client.get("/_ui/v1/subagents").status_code == 401
        assert client.get("/_ui/v1/threads/chat/subtasks").status_code == 401
    finally:
        client.close()


def test_task_api_is_read_only_and_cancellation_tool_is_not_exposed(api_client, monkeypatch):
    queue = MemoryQueue()
    monkeypatch.setattr("app.api.subagents.subagent_store", queue)
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.subagents.get_settings", lambda: settings())
    monkeypatch.setattr(business_store, "get_thread", lambda *args: {
        "context_version": 1, "agent_prompt": "用户设定的角色", "active_skill_ids": ["ppt-generation"],
    })
    assert api_client.post("/_ui/v1/threads/chat/subtasks", json={"instructions": "手动任务"}).status_code == 405
    task = queue.enqueue(SCOPE, "general-purpose", "自动分派的任务")
    assert api_client.post(f'/_ui/v1/threads/chat/subtasks/{task["task_id"]}/cancel').status_code == 404
    assert queue.get("alice", "chat", 1, task["task_id"])["status"] == "pending"
    assert api_client.post("/_ui/v1/threads/chat/subtasks/missing/cancel").status_code == 404
    assert "cancel_subagent_task" not in {tool.name for tool in CONTROL_TOOLS}


def test_stream_monitor_tracks_real_child_callbacks_and_keeps_content_private(monkeypatch):
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    class StreamingModel(FakeListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    queue = MemoryQueue()
    queue.enqueue(SCOPE, "general-purpose", "写作任务")
    row = queue.claim("worker", 4)
    model = StreamingModel(responses=["隐私正文内容"])
    runtime = AgentRuntime(settings())
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    worker = SubagentWorker(settings(), queue, runtime)
    worker.worker_id = "worker"
    timings = []

    async def save_timings(rows):
        timings.extend(rows)

    monkeypatch.setattr("app.run_timing.save_timings", save_timings)
    asyncio.run(worker.execute(row))
    saved = queue.rows[row["task_id"]]
    monitor = saved["monitor"]
    assert saved["status"] == "completed", saved["error"]
    assert monitor["phase"] == "finalizing"
    assert monitor["model_calls"] == 1
    assert monitor["chunks"] == len(saved["result"]) > 0
    assert monitor["model_started_at_ms"] <= monitor["first_chunk_at_ms"] <= monitor["last_chunk_at_ms"] <= monitor["model_ended_at_ms"]
    assert saved["result"] not in str(monitor)
    event, = [entry for entry in timings if entry[1] == "model.call"]
    assert event[2] == "completed"
    assert event[4]["task_id"] == row["task_id"]
    assert 0 <= event[5]["first_chunk_ms"] <= event[3]
    assert saved["result"] not in str(timings)


def test_live_monitor_shows_wait_then_stream_and_preserves_timeout():
    queue = MemoryQueue()
    queue.enqueue(SCOPE, "general-purpose", "慢任务")
    row = queue.claim("worker", 4)
    observed = []

    class SlowGraph:
        async def astream(self, inputs, config, **kwargs):
            monitor = config["callbacks"][0]
            await monitor.on_chat_model_start({}, [], run_id="first")
            await monitor.on_llm_new_token("", run_id="first")
            while queue.rows[row["task_id"]].get("monitor", {}).get("phase") != "waiting":
                await asyncio.sleep(0.01)
            observed.append("waiting")
            for _ in range(100):
                await monitor.on_llm_new_token("private", run_id="first")
            while queue.rows[row["task_id"]]["monitor"]["phase"] != "streaming":
                await asyncio.sleep(0.01)
            observed.append("streaming")
            await asyncio.sleep(10)
            yield "updates", {}

    worker = SubagentWorker(settings(subagent_timeout_seconds=2.6), queue,
                            SimpleNamespace(get_subagent=lambda skills, name: SlowGraph()))
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    saved = queue.rows[row["task_id"]]
    assert observed == ["waiting", "streaming"]
    assert saved["status"] == "failed" and saved["error"] == "子任务执行超时"
    assert saved["monitor"]["chunks"] == 100 and "private" not in str(saved["monitor"])


def test_monitor_counts_tool_chunks_and_parallel_tools_without_exposing_parameters(monkeypatch):
    from app.subagent_monitor import SubagentMonitor

    clock = iter([1000, 2000, 3000, 6000, 7000, 8000])
    monkeypatch.setattr("app.subagent_monitor.now_ms", lambda: next(clock))
    monitor = SubagentMonitor(4)

    async def model():
        await monitor.on_chat_model_start({}, [], run_id="first")
        chunk = SimpleNamespace(message=SimpleNamespace(tool_call_chunks=[{"args": "private"}]))
        await monitor.on_llm_new_token("", chunk=chunk, run_id="first")
        await monitor.on_retry(None, run_id="first")
        output = AIMessage(content="", usage_metadata={"input_tokens": 50, "output_tokens": 100, "total_tokens": 150})
        await monitor.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=output)]]), run_id="first")
        assert monitor.snapshot()["chunks"] == 1
        monitor.tool_started({"name": "read_file", "id": "a", "args": {"path": "private"}})
        monitor.tool_started({"name": "grep", "id": "b"})
        monitor.tool_returned("b", 1)
        snapshot = monitor.snapshot()
        assert snapshot["phase"] == "tools" and snapshot["tools"] == ["read_file"]
        assert snapshot["last_tokens_per_second"] == 25 and snapshot["retries"] == 1
        assert "private" not in str(snapshot)
        monitor.tool_returned("a", 2)
        await monitor.on_chat_model_start({}, [], run_id="second")
        await monitor.on_llm_new_token("late", run_id="first")
        waiting = monitor.snapshot()
        assert waiting["phase"] == "waiting" and waiting["chunks"] == 0
        assert waiting["model_calls"] == waiting["tool_calls"] == 2
        assert waiting["last_chunk_at_ms"] is None and not waiting["tools"]

    asyncio.run(model())


def test_worker_inherits_private_run_options_without_storing_credentials(monkeypatch):
    from app.models import ModelConnectionSpec, ThinkingOptions
    from app.run_guard import RunGuard
    from app.subagents import start_task
    from app.credential_redaction import redact_credentials

    queue = MemoryQueue()
    config = settings()
    seen = {}

    class ChildGraph:
        def __init__(self, options):
            self.options = options

        async def astream(self, inputs, config, **kwargs):
            await asyncio.sleep(0)
            spec = self.options.get("model_spec")
            if spec:
                assert redact_credentials(spec.api_key.get_secret_value()) == "[REDACTED]"
            seen[inputs["messages"][-1]["content"]] = self.options
            yield "updates", {"model": {"messages": [AIMessage(content="完成")]}}

    worker = SubagentWorker(config, queue, SimpleNamespace(get_subagent=lambda skills, name, **kw: ChildGraph(kw)))
    monkeypatch.setattr("app.subagents.subagent_worker", worker)
    monkeypatch.setattr("app.subagents.subagent_store", queue)
    monkeypatch.setattr("app.subagents.get_settings", lambda: config)
    guards = {}
    monkeypatch.setattr("app.run_guard._guards", guards)
    rows = []
    for name, options in [
        ("A", dict(model_spec=ModelConnectionSpec("custom", "https://custom.invalid", "private-token"),
                   thinking_options=ThinkingOptions(False, "chat_template_kwargs"))),
        ("B", dict(model_id="preset", thinking_options=ThinkingOptions(True))),
        ("C", dict(model_id="expired")),
    ]:
        guard = RunGuard(None, "alice", name)
        guard.model_options = options
        guards[guard.run_id] = guard
        start_task({**SCOPE, **guard.scope}, "researcher", name)
        assert queue.claim("another-worker", 4) is None
        rows.append(queue.claim(worker.worker_id, 4))
    assert "private-token" not in json.dumps(rows)
    guard.close(False)
    with pytest.raises(ValueError, match="模型配置已失效"):
        start_task({**SCOPE, **guard.scope, "requires_model_context": True}, "researcher", "expired")

    async def run():
        await asyncio.gather(*(worker.execute(row) for row in rows))

    asyncio.run(run())
    assert seen == {guard.thread_id: guard.model_options for guard in guards.values()}
    assert queue.rows[rows[-1]["task_id"]]["status"] == "failed"


def test_worker_stops_renewing_after_finish_failure():
    class BrokenQueue(MemoryQueue):
        def finish(self, *args):
            raise OSError("finish failed")

        def heartbeat(self, worker_id, live_ids):
            self.last_live = live_ids
            return super().heartbeat(worker_id, live_ids)

    async def run():
        queue = BrokenQueue()
        worker = SubagentWorker(settings(subagent_concurrency=1), queue)
        queue.enqueue(SCOPE, "general-purpose", "结束状态写入失败")
        row = queue.claim(worker.worker_id, 1)

        async def fail():
            queue.finish(row["task_id"], worker.worker_id, "completed")

        task = asyncio.create_task(fail())
        worker.active[row["task_id"]] = task
        await asyncio.gather(task, return_exceptions=True)
        worker.start()
        try:
            async with asyncio.timeout(3):
                while worker.active:
                    await asyncio.sleep(0.01)
            assert queue.last_live == []
            assert queue.rows[row["task_id"]]["status"] == "running"
        finally:
            await worker.stop()

    asyncio.run(run())


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("count,description,reason", [
    (7, '{"version":1, "objective":"提取分块…[历史参数共477字符，已缩略]', "历史"),
    (4, '[历史任务索引]{"task_id":"sub_1"}', "历史"),
    (3, '{"version": 1, "objective":"不完整"}', "outputs"),
])
def test_invalid_delegation_batch_corrected_once_before_dispatch(monkeypatch, stream, count, description, reason):
    from app.role_prompts import load_role_prompt

    calls = [dict(name="task", id=f"bad_{i}", args=dict(subagent_type="general-purpose",
             description=description)) for i in range(count)]
    model = ToolModel(responses=[AIMessage(content="", tool_calls=calls), AIMessage(content="需刷新批次")])
    runtime = AgentRuntime(settings())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.agent.runtime", runtime)
    monkeypatch.setattr("app.subagents.start_task", lambda *args: pytest.fail("invalid task dispatched"))
    args = ([{"role": "system", "content": load_role_prompt("screenwriter")},
             {"role": "user", "content": "继续"}], "alice", "chat", 1, [])

    async def run():
        client = AgentClient(runtime.settings)
        if stream:
            return [event async for event in client.astream_events(*args) if event["type"] == "trace"]
        return (await client.ainvoke(*args))["trace_messages"]

    assert not asyncio.run(run())
    assert len(model.received) == 2
    assert reason in model.received[1][0].text and "整批未执行" in model.received[1][0].text
    assert not any(m.type == "tool" for m in model.received[1])
