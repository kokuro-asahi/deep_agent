import asyncio
from types import SimpleNamespace

import pytest
from deepagents import create_deep_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent import AgentClient
from app.model_messages import model_messages
from app.output_guard import SummaryPrefix, is_handoff
from app.runtime import AgentRuntime

BAD = "<summary>\n1. Primary Request and Intent:\n任务\n9. Optional Next Step:\n无\n</summary>"


class FakeModel(FakeMessagesListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("second,expected", [
    (AIMessage(content="完成"), "完成"),
    (AIMessage(content=BAD), "本次回复生成异常，请重试。"),
    (AIMessage(content="", tool_calls=[{"name": "write_todos", "args": {}, "id": "bad"}]),
     "本次回复生成异常，请重试。"),
])
def test_handoff(monkeypatch, stream, second, expected):
    model = FakeModel(responses=[AIMessage(content=BAD), second, AIMessage(content="多余调用")])
    runtime = AgentRuntime(SimpleNamespace())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    monkeypatch.setattr("app.agent.runtime.get_agent", lambda skills: graph)
    client = AgentClient(SimpleNamespace(agent_backend="deepagents", max_tool_calls=10))
    messages = model_messages(None, "请用中文", [{"type": "text", "text": "完成任务"}])

    async def run():
        if stream:
            events = [e async for e in client.astream_events(messages, "u", "chat", 1, [])]
            return "".join(e["text"] for e in events if e["type"] == "text")
        return (await client.ainvoke(messages, "u", "chat", 1, []))["message"]

    assert asyncio.run(run()) == expected
    assert model.i == 2
    state = graph.get_state({"configurable": {"thread_id": "u:chat:v1"}})
    assert [m.text for m in state.values["messages"] if m.type == "ai"] == [expected]


def test_fragmented_summary():
    prefix = SummaryPrefix()
    assert not any(prefix.feed(char) for char in "  " + BAD)
    assert prefix.hold
    assert not is_handoff("<summary>普通文章摘要</summary>")
    assert SummaryPrefix().feed("普通回答") == "普通回答"


def test_receipt_fallback_and_retry_request():
    from langchain.agents.middleware import ModelRequest, ModelResponse
    from langchain_core.messages import SystemMessage
    from app.agent_execution_guard import current_guard
    from app.output_guard import OutputGuardMiddleware

    calls = []
    def handler(request):
        calls.append(request)
        return ModelResponse(result=[AIMessage(content=BAD)])

    request = ModelRequest(model=FakeModel(responses=[]), messages=[], tools=[{"name": "publish"}],
                           system_message=SystemMessage(content="原始提示"))
    token = current_guard.set(SimpleNamespace(progress=SimpleNamespace(published=["报告.md", "报告.pdf"])))
    try:
        result = OutputGuardMiddleware().wrap_model_call(request, handler)
    finally:
        current_guard.reset(token)
    assert len(calls) == 2
    assert calls[0].tools and not calls[1].tools
    assert "禁止输出内部摘要" in calls[1].system_message.text
    assert result.result[0].text == "已交付文件：报告.md、报告.pdf"


@pytest.mark.parametrize("text", ["<summary>文章概要</summary>", "普通回复", "1. 正常列表"])
def test_normal_reply_does_not_retry(text):
    from langchain.agents.middleware import ModelResponse
    from app.output_guard import OutputGuardMiddleware

    response = ModelResponse(result=[AIMessage(content=text)])
    assert OutputGuardMiddleware().wrap_model_call(None, lambda request: response) is response
