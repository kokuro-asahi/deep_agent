import asyncio
import threading
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent import AgentClient, join_thread
from app.agent_middleware import RunCancellationMiddleware
from app.background_runs import BackgroundRuns, subscribe_run
from app.run_cancellation import cancellation_scope
from app.runtime import AgentRuntime


def test_durable_cancel_waits_for_cleanup_and_replays_without_error(monkeypatch):
    monkeypatch.setattr("app.background_runs.POLL_SECONDS", 0.001)
    row = {"run_id": "run", "user_id": "alice", "thread_id": "chat", "status": "running"}
    events = []
    cleanup_started, release = asyncio.Event(), asyncio.Event()

    class Store:
        def get_run(self, user, run): return row.copy() if user == "alice" else None
        def append(self, run, batch):
            events.extend({"sequence": seq, "event": name, "data": data} for seq, name, data in batch)
        def read(self, user, run, after, limit=200):
            return [event for event in events if event["sequence"] > after][:limit]
        def finish_cancel(self, user, run):
            assert release.is_set()
            row.update(status="cancelled", message="已输出内容")
            return row.copy()

    class Service:
        _run_guard = SimpleNamespace(run_id="run", thread_id="chat")
        async def prepare_run(self, request): pass
        async def initialize_stream(self, request): pass
        async def finish_run(self): pass
        async def run_stream(self, request):
            try:
                yield "run.started", row.copy()
                yield "message.delta", {"text": "已输出内容"}
                await asyncio.Event().wait()
            finally:
                cleanup_started.set()
                await release.wait()

    async def run():
        store = Store()
        manager = BackgroundRuns(store)
        await manager.submit(Service(), SimpleNamespace(user_id="alice"))
        owner = manager.tasks["run"]
        # This write represents a cancellation accepted by another API worker.
        row["status"] = "cancelling"
        await asyncio.wait_for(cleanup_started.wait(), 2)
        assert not owner.done() and row["status"] == "cancelling"
        assert not any(event["event"] in {"run.cancelled", "run.failed"} for event in events)
        release.set()
        await asyncio.wait_for(owner, 2)
        assert [event["event"] for event in events][-1] == "run.cancelled"
        assert not any(event["event"] == "run.failed" for event in events)
        replay = "".join([item async for item in subscribe_run("alice", "run", store=store)])
        assert "已输出内容" in replay and "run.cancelled" in replay
        snapshot = "".join([item async for item in subscribe_run("alice", "run", after=100, store=store)])
        assert "run.snapshot" in snapshot and '"cancelled"' in snapshot

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["model", "tool"])
def test_cancelled_scope_blocks_sync_and_async_dispatch(kind):
    middleware = RunCancellationMiddleware()
    calls = []
    with cancellation_scope() as signal:
        signal.set()
        with pytest.raises(asyncio.CancelledError):
            getattr(middleware, f"wrap_{kind}_call")(None, lambda request: calls.append(request))
        async def run():
            with pytest.raises(asyncio.CancelledError):
                await getattr(middleware, f"awrap_{kind}_call")(None, lambda request: calls.append(request))
        asyncio.run(run())
    assert not calls


def test_repeated_cancellation_keeps_ownership_until_sync_work_finishes():
    entered, release = threading.Event(), threading.Event()
    def operation():
        entered.set()
        release.wait(3)

    async def run():
        task = asyncio.create_task(join_thread(operation))
        try:
            while not entered.is_set(): await asyncio.sleep(0.001)
            for _ in range(2):
                task.cancel()
                await asyncio.sleep(0.01)
                assert not task.done()
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
    asyncio.run(run())


def test_async_tool_wrapper_drains_sync_tool_before_acknowledging_cancel():
    middleware = RunCancellationMiddleware()
    entered, release = threading.Event(), threading.Event()
    def operation():
        entered.set()
        release.wait(3)
    async def handler(request):
        return await asyncio.to_thread(operation)
    async def run():
        with cancellation_scope() as signal:
            task = asyncio.create_task(middleware.awrap_tool_call(SimpleNamespace(tool=SimpleNamespace(coroutine=None)), handler))
            try:
                while not entered.is_set(): await asyncio.sleep(0.001)
                task.cancel()
                await asyncio.sleep(0.01)
                assert signal.is_set() and not task.done()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
    asyncio.run(run())


def test_sync_agent_does_not_dispatch_tools_or_another_model_after_cancel(monkeypatch):
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    entered, release = threading.Event(), threading.Event()
    calls = []
    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs): return self
        def _generate(self, messages, **kwargs):
            calls.append("model")
            entered.set()
            release.wait(3)
            return super()._generate(messages, **kwargs)
    def side_effect():
        """Perform an externally visible operation."""
        calls.append("tool")
        return "done"

    runtime = AgentRuntime(SimpleNamespace())
    runtime.checkpointer = InMemorySaver()
    model = Model(responses=[AIMessage(content="", tool_calls=[{"id": "call", "name": "side_effect", "args": {}}])])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [side_effect])
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    monkeypatch.setattr("app.agent.runtime.get_agent", lambda skills: graph)
    client = AgentClient(SimpleNamespace(agent_backend="deepagents", max_tool_calls=10))

    async def run():
        with cancellation_scope() as signal:
            async def consume():
                return [event async for event in client.astream_events([{"role": "user", "content": "执行"}], "alice", "chat", 1, [])]
            task = asyncio.create_task(consume())
            try:
                while not entered.is_set(): await asyncio.sleep(0.001)
                signal.set()
                task.cancel()
                await asyncio.sleep(0.01)
                assert not task.done()
            finally:
                release.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        assert calls == ["model"]
        # A new invocation must repair unfinished tool-call history and must
        # never replay the old tool simply to make that history valid.
        model.responses = [AIMessage(content="继续新一轮")]
        result = await client.ainvoke([{"role": "user", "content": "新问题"}], "alice", "chat", 1, [])
        assert result["message"] == "继续新一轮"
        assert "tool" not in calls

    asyncio.run(run())


def test_next_turn_repairs_unanswered_tool_calls_before_new_user_message(monkeypatch):
    from deepagents import create_deep_agent
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
    received = []
    class Model(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs): return self
        def _generate(self, messages, **kwargs):
            received.extend(messages)
            return super()._generate(messages, **kwargs)
    runtime = AgentRuntime(SimpleNamespace())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: Model(responses=[AIMessage(content="新回复")]))
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    config = {"configurable": {"thread_id": "interrupted"}}
    graph.update_state(config, {"messages": [HumanMessage(content="旧问题"), AIMessage(content="", tool_calls=[
        {"id": "finished", "name": "read_file", "args": {}}, {"id": "unfinished", "name": "read_file", "args": {}}]),
        ToolMessage(content="原结果", tool_call_id="finished")]})
    graph.invoke({"messages": [HumanMessage(content="新问题")]}, config)
    missing = next(message for message in received if message.type == "tool" and message.tool_call_id == "unfinished")
    assert missing.status == "error" and "interrupted" in missing.content
    assert received.index(missing) < next(index for index, message in enumerate(received) if message.content == "新问题")
    assert next(message.content for message in received if message.type == "tool" and message.tool_call_id == "finished") == "原结果"


def test_cancel_api_checks_ownership_and_is_available_to_public_and_ui(monkeypatch):
    from app.auth import get_current_user
    from app.business_store import business_store
    from app.main import create_app
    from app.run_events import run_event_store
    from app.schemas import CurrentUser
    calls = []
    def cancel(user, run):
        calls.append((user, run))
        return {"run_id": run, "status": "cancelling"} if user == "alice" else None
    monkeypatch.setattr(run_event_store, "request_cancel", cancel)
    monkeypatch.setattr(business_store, "start_api_request_log", lambda **kwargs: None)
    app = create_app()
    client = TestClient(app)  # No lifespan: do not connect production services.
    try:
        assert client.post("/v1/runs/run/cancel?user_id=bob").status_code == 404
        assert client.post("/v1/runs/run/cancel").status_code == 422
        assert client.post("/_ui/v1/runs/run/cancel").status_code == 401
        for _ in range(2):
            response = client.post("/v1/runs/run/cancel?user_id=alice")
            assert response.json()["status"] == "cancelling"
        app.dependency_overrides[get_current_user] = lambda: CurrentUser(
            user_id="alice", username="alice", access_level=1, is_admin=False)
        response = client.post("/_ui/v1/runs/run/cancel", json={"user_id": "bob"})
        assert response.status_code == 200 and calls[-1] == ("alice", "run")
    finally:
        client.close()
