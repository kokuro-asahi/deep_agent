import asyncio

import pytest

from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage

from app.agent_execution_guard import ExecutionGuard, ExecutionMiddleware, current_guard
from test_subagents import ToolModel, settings


@pytest.mark.parametrize("blocked", [True, False])
def test_child_parallel_tool_ids(blocked):
    def lookup(value: str):
        """Return the given value."""
        return value

    calls = [dict(name="lookup", args={"value": str(i)}, id=key)
             for i, key in enumerate([None, "original", None, " "])]
    model = ToolModel(responses=[AIMessage(content="", tool_calls=calls), AIMessage(content="done")])
    graph = create_agent(model, tools=[lookup], middleware=[ExecutionMiddleware()])
    guard = ExecutionGuard(settings(), None, child=True)
    if blocked:
        guard.admit = lambda call: "blocked"
    token = current_guard.set(guard)
    try:
        result = asyncio.run(graph.ainvoke({"messages": [("user", "lookup")]}))
    finally:
        current_guard.reset(token)
    messages = result["messages"]
    ids = [call["id"] for call in messages[1].tool_calls]
    assert ids[1] == "original"
    assert len(set(ids)) == 4 and all(key.strip() for key in ids)
    if blocked:
        assert {m.tool_call_id for m in messages if isinstance(m, ToolMessage) and m.status == "error"} == set(ids)
        return
    assert {m.tool_call_id: m.content for m in messages if isinstance(m, ToolMessage)} == {
        key: str(i) for i, key in enumerate(ids)
    }


@pytest.mark.parametrize("child", [True, False, None])
@pytest.mark.parametrize("recover", [True, False])
def test_empty_name_retries_whole_batch_before_dispatch(child, recover):
    from app.errors import AppError
    from app.subagent_budget import SubagentToolBudgetMiddleware

    executed = []

    def lookup(value: str):
        """Return the given value."""
        executed.append(value)
        return value

    def malformed():
        return AIMessage(content="", tool_calls=[
            dict(name="lookup", args={"value": "discarded"}, id="old"),
            dict(name="", args={}, id=None),
        ])

    valid = AIMessage(content="", tool_calls=[dict(name="lookup", args={"value": "ok"}, id=None)])
    responses = [malformed(), valid, AIMessage(content="done")] if recover else [malformed() for _ in range(4)]
    model = ToolModel(responses=responses)
    middleware = [ExecutionMiddleware()]
    if child:
        middleware.append(SubagentToolBudgetMiddleware(1))
    graph = create_agent(model, tools=[lookup], middleware=middleware)
    token = current_guard.set(None if child is None else ExecutionGuard(settings(), None, child=child))
    try:
        def invoke():
            state = {"messages": [("user", "lookup")]}
            return asyncio.run(graph.ainvoke(state)) if child else graph.invoke(state)

        if not recover:
            with pytest.raises(AppError, match="缺少工具名称"):
                invoke()
            assert len(model.received) == 4
            assert executed == []
            return
        messages = invoke()["messages"]
        assert executed == ["ok"]
        assert messages[1].tool_calls[0]["id"] == messages[2].tool_call_id
        assert messages[2].tool_call_id.startswith("call_")
    finally:
        current_guard.reset(token)
