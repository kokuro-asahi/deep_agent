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


def test_compressed_window_replaces_long_results_and_reapplies_preview():
    import json
    from app.summary_tools import read_tool_result

    middleware = AgentRuntime(SimpleNamespace()).create_summary_middleware(
        FakeListChatModel(responses=["summary"]), StateBackend())
    search = json.dumps({"query": "调研", "results": [
        {"title": f"来源{i}", "url": f"https://example.org/{i}", "snippet": "资料" * 400}
        for i in range(5)]}, ensure_ascii=False)
    messages = [HumanMessage(content="历史")]
    for i, text in enumerate([search, "短结果", "前" * 3000 + "中" * 3000 + "尾" * 500, "短", "长" * 9000]):
        name = "bocha_search" if i == 0 else "other"
        messages.extend([AIMessage(content="", tool_calls=[dict(id=str(i), name=name, args={})]),
                         ToolMessage(id=f"result-{i}", name=name, content=text, tool_call_id=str(i))])
    history, kept = middleware._partition_messages(messages, 1)
    assert history == messages[:1]
    assert len(kept) == 10
    assert all(len(m.text) <= 2000 for m in kept)
    assert "来源4" in kept[1].text and "https://example.org/4" in kept[1].text
    assert kept[3] is messages[4]
    assert "尾" in kept[5].text and "read_tool_result" in kept[5].text
    assert [(m.id, m.tool_call_id) for m in kept[1::2]] == [(m.id, m.tool_call_id) for m in messages[2::2]]
    event = dict(created_at_index=len(messages), cutoff_index=1,
                 summary_message=middleware._build_new_messages_with_path("摘要", None)[0])
    fresh = ToolMessage(content="新" * 3000, tool_call_id="new")
    request = SimpleNamespace(messages=messages + [fresh], state={"_summarization_event": event})
    view = middleware._get_effective_messages(request)
    assert view[1:-1] == kept and view[-1] is fresh
    assert messages[2].text == search
    runtime = SimpleNamespace(state={"messages": messages})
    assert read_tool_result.func("1", runtime) == "短结果\n[原文结束]"
    page = read_tool_result.func("result-2", runtime, 3000)
    assert page.startswith("中" * 1800) and "offset=4800" in page
    assert "找不到" in read_tool_result.func("other-run", runtime)


def test_oversized_short_history_needs_no_summary_to_clip():
    middleware = AgentRuntime(SimpleNamespace(agent_summary_trigger_tokens=3000)).create_summary_middleware(
        FakeListChatModel(responses=["summary"]), StateBackend())
    messages = [HumanMessage(content="任务"),
                AIMessage(content="", tool_calls=[dict(id="abc", name="test", args={})]),
                ToolMessage(content="a" * 18000, tool_call_id="abc")]
    assert middleware._truncate_args(messages, 2999)[0][-1] is messages[-1]
    view, changed = middleware._truncate_args(messages, 3000)
    assert changed and len(view[-1].text) <= 2000
    assert view[-1].tool_call_id == "abc" and len(messages[-1].text) == 18000


def test_progress_uses_current_plan_without_modifying_saved_summary():
    middleware = AgentRuntime(SimpleNamespace()).create_summary_middleware(
        FakeListChatModel(responses=["summary"]), StateBackend())
    first = middleware._build_new_messages_with_path("摘要", None)[0]
    state = {"messages": [HumanMessage(content="评估剧本"), HumanMessage(content="继续")],
             "todos": [{"status": status, "content": text} for status, text in
                       zip(("completed", "in_progress", "pending"), ("提取", "分析", "交付"))]}
    request = SimpleNamespace(messages=[first], state=state, override=lambda **kw: SimpleNamespace(**kw))
    view = middleware._with_progress(request)
    assert all(t in view.messages[0].text for t in ("评估剧本", "继续", "已完成：提取", "当前进度：分析", "剩余工作：交付"))
    assert "评估剧本" not in first.text


def test_model_timing_contains_summary_flag_and_usage():
    from app.run_timing import GraphTimings
    timing = GraphTimings()
    timing.on_chat_model_start({}, [[]], run_id="m", metadata={"lc_source": "summarization"})
    msg = AIMessage(content="private", usage_metadata=dict(input_tokens=500, output_tokens=10, total_tokens=510))
    timing.on_llm_end(SimpleNamespace(generations=[[SimpleNamespace(message=msg)]]), run_id="m")
    info, output = timing.rows[0][-2:]
    assert info["summarization"] and output["input_tokens"] == 500 and output["total_tokens"] == 510
    assert "private" not in str(timing.rows)

    timing.record_compression({"model": {"_summarization_event": {
        "created_at_index": 42, "cutoff_index": 32, "summary_message": msg, "file_path": "private"}}})
    assert timing.rows[-1][1] == "context.compressed"
    assert timing.rows[-1][-1] == {"history_messages": 42, "retained_messages": 10, "archived": True}
    assert "private" not in str(timing.rows)


def test_progress_snapshot_reapplied_after_compression_without_stale_copies():
    from langchain.agents.middleware import ModelRequest
    model = FakeListChatModel(responses=["summary"])
    middleware = AgentRuntime(SimpleNamespace()).create_summary_middleware(model, StateBackend())
    first = middleware._build_new_messages_with_path("摘要", None)[0]
    messages = [HumanMessage(content="分析报告"), AIMessage(content="历史")]
    event = dict(created_at_index=2, cutoff_index=2, summary_message=first)
    progress = dict(files=["/report"], evidence=[("read_file", "r1")],
                    failures=[("execute", "f1")], calls_since_progress=8)
    state = {"messages": messages, "_summarization_event": event, "task_progress": progress}
    request = ModelRequest(model=model, messages=messages, state=state)
    for count in (8, 12):
        progress["calls_since_progress"] = count
        view = middleware._get_effective_messages(request)[0].text
        assert all(t in view for t in ["/report", "r1", "f1", f"调用次数：{count}"])
        assert view.count("调用次数：") == 1
    assert "/report" not in first.text
