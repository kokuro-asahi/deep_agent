import asyncio
import json
from threading import Barrier
from types import SimpleNamespace

import pytest
from deepagents import create_deep_agent
from app.subagents import compiled_subagents
from langchain_core.messages import AIMessage, ToolMessage

from app.agent_execution_guard import ExecutionGuard, ExecutionMiddleware, current_guard
from app.sandbox.novel_batch import batch_task
from test_subagents import SCOPE, ToolModel, settings


@pytest.mark.parametrize("asynchronous", [False, True])
@pytest.mark.parametrize("stale", [False, True])
def test_native_batch(monkeypatch, asynchronous, stale):
    chunks = [f"chunk_{i:03}" for i in range(1, 12)]
    exclude = ["chunk_011"] if asynchronous else []
    selected = [k for k in chunks if k not in exclude]
    barrier = Barrier(len(selected), timeout=5)

    def download(paths):
        state = {"next_batch": chunks[:-1] if stale else chunks}
        data = [state] + [
            dict(version=1, objective="提取本块",
                 inputs=[dict(path=f"/workspace/novel-adaptation/chunks/{k}.txt")],
                 outputs=[dict(id=k, path=k+".json", acceptance=["有效 JSON"])])
            for k in selected]
        assert len(paths) == len(data)
        return [SimpleNamespace(content=json.dumps(d).encode(), error=None) for d in data]

    ids = set()

    def start_task(scope, subagent_type, description):
        """Run a native task."""
        key = json.loads(description)["outputs"][0]["id"]
        ids.add(scope["tool_call_id"])
        barrier.wait()
        return dict(status="failed" if key == chunks[1] else "completed", result=key)

    monkeypatch.setattr("app.subagents.start_task", start_task)
    middleware = ExecutionMiddleware()
    middleware.batch_workspace = SimpleNamespace(download_files=download)
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[dict(name="batch_task", args={"exclude": exclude}, id="batch")]),
        AIMessage(content="结束")])
    graph = create_deep_agent(model=model, tools=[batch_task], middleware=[middleware],
                              subagents=compiled_subagents())
    guard = ExecutionGuard(settings(), None, active_skill_ids=["小说改编开发助手"])
    guard.deliveries.clear()  # This graph ends after extraction, before publication.
    guard.observe(dict(name="execute", args={"command": "python3 workflow.py split --batch-size 16"}),
                  ToolMessage(content="\n".join(f"{k} 缺失，请补提取" for k in chunks), tool_call_id="split"))
    token = current_guard.set(guard)
    try:
        inputs = {"messages": [("user", "提取")]}
        config = {"configurable": {"subagent_scope": SCOPE}}
        result = asyncio.run(graph.ainvoke(inputs, config)) if asynchronous else graph.invoke(inputs, config)
    finally:
        current_guard.reset(token)
    replies = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert "batch_task" in model.offered[0] and "task" not in model.offered[0]
    if stale:
        assert guard.tasks == 0 and "未派发" in replies[0].text
        return
    assert ids == {m.tool_call_id for m in replies}
    assert len(ids) == guard.tasks == len(selected)
    assert sorted(json.loads(m.text)["result"] for m in replies) == selected
    assert sum(json.loads(m.text)["status"] == "failed" for m in replies) == 1
    assert "task" in model.offered[-1] and "batch_task" not in model.offered[-1]
