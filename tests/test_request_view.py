import asyncio
from types import SimpleNamespace

from deepagents.backends.state import StateBackend
from langchain.agents.middleware import ModelRequest, TodoListMiddleware
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.request_view import compact_history
from app.runtime import AgentRuntime
from app.summary_tools import _preview, read_tool_result


def pair(i, name="execute", text="details\n[Command succeeded with exit code 0]"):
    return [AIMessage(content="", tool_calls=[dict(id=str(i), name=name, args={})]),
            ToolMessage(content=text, tool_call_id=str(i), name=name)]


def test_delivery_only_and_recovery():
    old = pair(0)
    tail = sum((pair(i) for i in range(1, 5)), [])
    published = pair(5, "publish_sandbox_files", '{"status":"succeeded","files":[{"id":"file"}]}')
    raw = old + tail + published
    result = compact_history(raw, _preview)
    assert result[1:] == raw[2:] and "result_id" in result[0].text
    assert read_tool_result.func("0", SimpleNamespace(state={"messages": raw})).startswith(old[1].text)
    followup = raw + [HumanMessage(content="继续")]
    assert compact_history(followup, _preview) == followup
    for failure in ('{"status":"failed"}', "invalid"):
        raw[-1].content = failure
        assert compact_history(raw, _preview) == raw
    raw[-1].content = '{"status":"succeeded","files":[{}]}'
    old[1].status = "error"
    assert compact_history(raw, _preview) == raw


def test_parallel_and_signed_blocks():
    a, b = pair(1), pair(2)
    a[0].tool_calls += b[0].tool_calls
    signed = pair(3, "write_file", "Updated file /file")
    signed[0].content = [{"type": "text", "text": "signed"}]
    raw = a + b[1:] + signed + sum((pair(i) for i in range(4, 9)), [])
    assert compact_history(raw, _preview) == raw


def test_sync_async_final_view():
    model = FakeListChatModel(responses=["ok"])
    middleware = AgentRuntime(SimpleNamespace()).create_summary_middleware(model, StateBackend())
    todo = TodoListMiddleware().tools[0]
    raw = [HumanMessage(content="goal")] + pair(0, "write_file", "Updated file /x")
    raw += sum((pair(i) for i in range(1, 6)), [])
    request = ModelRequest(model=model, messages=raw, state={"messages": raw}, tools=[read_tool_result, todo])
    seen = []

    def collect(req):
        seen.append(req)
        return AIMessage(content="ok")

    async def async_collect(req):
        return collect(req)

    middleware.wrap_model_call(request, collect)
    asyncio.run(middleware.awrap_model_call(request, async_collect))
    assert len(seen) == 2
    for req in seen:
        assert req.messages[0] == raw[0] and req.messages[2:] == raw[3:]
        assert len(req.tools[1].description) < len(todo.description)
    assert len(raw) == 13 and raw[2].text == "Updated file /x"
    middleware.wrap_model_call(request.override(tools=[]), collect)
    assert seen[-1].messages == raw


def test_exact_plan_echo_only():
    from app.request_view import model_view
    model = FakeListChatModel(responses=["ok"])
    todos = [{"content": "draft", "status": "pending"}]
    raw = pair(1, "write_todos", f"Updated todo list to {todos}")
    raw[0].tool_calls[0]["args"]["todos"] = todos
    request = ModelRequest(model=model, messages=raw, state={"messages": raw}, tools=[read_tool_result])
    assert model_view(request, _preview).messages[1].text == "计划已更新。"
    assert "draft" in raw[1].text
    raw[1].content += " warning"
    assert model_view(request, _preview).messages == raw
