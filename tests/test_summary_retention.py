from types import SimpleNamespace

from deepagents.backends.state import StateBackend
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.runtime import AgentRuntime


def test_summary_preserves_recent_messages_and_tool_pairs():
    runtime = AgentRuntime(SimpleNamespace(agent_summary_trigger_tokens=80000))
    middleware = runtime.create_summary_middleware(FakeListChatModel(responses=["summary"]), StateBackend())
    messages = [HumanMessage(content=str(i)) for i in range(15)]
    assert not middleware._should_summarize(messages, 79999)
    assert middleware._should_summarize(messages, 80000)
    assert middleware._determine_cutoff_index(messages) == 5

    messages[4:6] = [
        AIMessage(content="", tool_calls=[{"name": "read_file", "args": {}, "id": "read"}]),
        ToolMessage(content="result", tool_call_id="read"),
    ]
    assert middleware._determine_cutoff_index(messages) == 4


def test_summary_and_resume_prompts(monkeypatch):
    from deepagents.middleware.summarization import DEEPAGENTS_DEFAULT_SUMMARY_PROMPT

    runtime = AgentRuntime(SimpleNamespace())
    model = FakeListChatModel(responses=["summary"])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda ids: [])
    for child in (False, True):
        prompt = runtime.deep_agent_kwargs(child=child)["system_prompt"]
        assert "摘要和最近消息" in prompt
        assert "重新通读" in prompt

    middleware = runtime.create_summary_middleware(model, StateBackend())
    messages = [HumanMessage(content="unique-history-marker")]
    rendered = middleware._lc_helper._format_summary_prompt(messages)
    assert "文件覆盖" in rendered and "当前阶段" in rendered
    assert rendered.count("unique-history-marker") == 1
    assert DEEPAGENTS_DEFAULT_SUMMARY_PROMPT.format(messages="{messages}").split("{messages}")[0] in rendered
