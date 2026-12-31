"""Budget experiments use the production child graph and real sandbox file tools."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from app.runtime import AgentRuntime
from app.subagents import SubagentWorker
from sandbox_helpers import sandbox
from test_subagents import ToolModel, settings
from test_subagent_workspace import workspace_for


@pytest.fixture
def events(monkeypatch):
    recorded = []
    monkeypatch.setattr("app.business_store.business_store.record_agent_event", lambda **event: recorded.append(event))
    return recorded


def run_worker(sandbox, monkeypatch, responses, *, limit=2, instructions="保存研究成果"):
    backend, queue, row = workspace_for(sandbox, instructions=instructions)
    model = ToolModel(responses=responses)
    config = settings(sandbox_enabled=True, subagent_max_tool_calls=limit)
    runtime = AgentRuntime(config)
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    worker = SubagentWorker(config, queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    return backend, queue.rows[row["task_id"]], model


def call(name, call_id, **args):
    return dict(name=name, id=call_id, args=args)


def test_parallel_overflow_is_blocked_before_file_side_effects(sandbox, monkeypatch, events):
    """Old worker writes all three files, then notices its two-call limit."""
    calls = [call("write_file", f"write-{i}", file_path=f"/workspace/subtasks/sub_1/draft-{i}.md",
                  content=f"第{i}部分正文") for i in range(3)]
    backend, row, model = run_worker(sandbox, monkeypatch, [
        AIMessage(content="", tool_calls=calls), AIMessage(content="保存了前两部分，第三部分待续做"),
    ])
    files = {item["path"].split("/")[-1] for item in row["files"]}
    assert "draft-2.md" not in files, "超预算的第三次写入已经发生"
    assert {"draft-0.md", "draft-1.md", "final_response.md"} <= files
    assert row["status"] == "failed"
    assert "预算" in row["error"]
    assert "第三部分待续做" in row["result"]
    terminal = [event for event in events if event["status"] != "started"]
    assert sorted(event["status"] for event in terminal) == ["blocked", "completed", "completed"]
    assert {event["input_summary"]["tool_call_id"] for event in terminal} == {"write-0", "write-1", "write-2"}
    assert all(event["input_summary"]["task_id"] == row["task_id"] for event in events)
    assert "部分正文" not in json.dumps(events, ensure_ascii=False)
    assert max(event["output_summary"]["executed_calls"] for event in terminal) == 2


def test_last_call_can_save_progress_and_finish_normally(sandbox, monkeypatch, events):
    data = dict(version=1, objective="交付报告", inputs=[],
                outputs=[dict(id="report", path="report.md", acceptance=["完整报告及依据"])])
    progress = "/workspace/subtasks/sub_1/progress.json"
    backend, row, model = run_worker(sandbox, monkeypatch, [
        AIMessage(content="", tool_calls=[call("write_file", "save", file_path="/workspace/subtasks/sub_1/report.md",
                                              content="完整报告及依据，已经核查")]),
        AIMessage(content="", tool_calls=[call("edit_file", "checkpoint", file_path=progress,
            old_string=json.dumps(dict(completed=[], remaining=["report"], blockers=[]), ensure_ascii=False),
            new_string=json.dumps(dict(completed=["report"], remaining=[], blockers=[])))]),
        AIMessage(content="报告与自检进度均已保存"),
    ], instructions=json.dumps(data))
    assert row["status"] == "completed", row["error"]
    prompts = [str(messages[0].content) for messages in model.received]
    assert "剩余 2" in prompts[0]
    assert "剩余 1" in prompts[1]
    assert "剩余 0" in prompts[2]


def test_exact_budget_with_unchecked_output_preserves_handoff_without_claiming_success(sandbox, monkeypatch, events):
    data = dict(version=1, objective="交付并自检报告", inputs=[],
                outputs=[dict(id="report", path="report.md", acceptance=["完整报告且已自检"])])
    backend, row, model = run_worker(sandbox, monkeypatch, [
        AIMessage(content="", tool_calls=[call("write_file", "save", file_path="/workspace/subtasks/sub_1/report.md", content="待自检的报告")]),
        AIMessage(content="正文已保存，额度用尽，尚未自检。请保留原标准续做。"),
    ], limit=1, instructions=json.dumps(data))
    assert row["status"] == "failed"
    assert "尚未完成" in row["error"]
    assert "尚未自检" in row["result"]
    assert {item["path"].split("/")[-1] for item in row["files"]} == {"report.md", "progress.json", "final_response.md"}


def test_provider_ignoring_text_only_closeout_cannot_loop_or_write(sandbox, monkeypatch, events):
    backend, row, model = run_worker(sandbox, monkeypatch, [
        AIMessage(content="", tool_calls=[call("write_file", "first", file_path="/workspace/subtasks/sub_1/first.md", content="已保存")]),
        AIMessage(content="", tool_calls=[call("write_file", "late", file_path="/workspace/subtasks/sub_1/late.md", content="超额")]),
    ], limit=1)
    assert len(model.received) == 2
    assert row["status"] == "failed"
    assert {item["path"].split("/")[-1] for item in row["files"]} == {"first.md", "final_response.md"}


def test_zero_budget_setting_keeps_unlimited_semantics(sandbox, monkeypatch, events):
    backend, row, model = run_worker(sandbox, monkeypatch, [
        AIMessage(content="", tool_calls=[call("write_file", f"write-{i}",
            file_path=f"/workspace/subtasks/sub_1/{i}.md", content="正文") for i in range(3)]),
        AIMessage(content="全部完成"),
    ], limit=0)
    assert row["status"] == "completed"
    assert len(row["files"]) == 4
    terminal = [event for event in events if event["status"] != "started"]
    assert len(terminal) == 3
    assert all(event["output_summary"]["remaining"] is None for event in terminal)


def test_cached_graph_budgets_are_isolated_between_concurrent_tasks(monkeypatch, events):
    from langchain.tools import tool

    @tool
    async def bocha_search(query: str) -> str:
        """Read a source with a short asynchronous delay."""
        await asyncio.sleep(0.01)
        return query

    # One graph is used concurrently. Each invocation must get its own two
    # slots, even though all model replies are produced by the same instance.
    model = ToolModel(responses=[AIMessage(content="", tool_calls=[
        call("bocha_search", f"source-{i}", query=str(i)) for i in range(3)
    ])])
    runtime = AgentRuntime(settings(subagent_max_tool_calls=2))
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [bocha_search])
    graph = runtime.get_subagent([], "researcher")
    assert runtime.get_subagent([], "researcher") is graph

    async def invoke():
        return await graph.ainvoke({"messages": [{"role": "user", "content": "并行研究"}]})

    async def experiment():
        return await asyncio.gather(invoke(), invoke())

    for result in asyncio.run(experiment()):
        assert result["subagent_budget_blocked"] > 0
        completed = [message for message in result["messages"] if message.type == "tool" and message.status == "success"]
        assert len(completed) == 2


def test_budget_survives_compaction_of_tool_message_history(monkeypatch):
    from langchain.agents.middleware import AgentMiddleware
    from langchain_core.messages import HumanMessage, RemoveMessage
    from langgraph.graph.message import REMOVE_ALL_MESSAGES

    class CompactHistory(AgentMiddleware):
        def before_model(self, state, runtime):
            if state.get("thread_tool_call_count", {}).get("__all__") == 1:
                return {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), HumanMessage(content="第一份资料已核查，继续第二份") ]}

        async def abefore_model(self, state, runtime):
            return self.before_model(state, runtime)

    reads = []

    def bocha_search(query: str) -> str:
        """Read a source."""
        reads.append(query)
        return "来源"

    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[call("bocha_search", "first", query="甲")]),
        AIMessage(content="", tool_calls=[call("bocha_search", "second", query="乙")]),
        AIMessage(content="汇总已有资料"),
    ])
    runtime = AgentRuntime(settings(subagent_max_tool_calls=2))
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr(runtime, "create_summary_middleware", lambda *a: CompactHistory())
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [bocha_search])
    graph = runtime.get_subagent([], "researcher")
    result = asyncio.run(graph.ainvoke({"messages": [{"role": "user", "content": "查两份资料"}]}))
    assert reads == ["甲", "乙"]
    assert "剩余 1" in str(model.received[1][0].content)
    assert "剩余 0" in str(model.received[2][0].content)
    assert not any(message.type == "tool" and message.tool_call_id == "first" for message in result["messages"])


def test_failed_tool_consumes_budget_and_is_logged(monkeypatch, sandbox, events):
    backend, row, model = run_worker(sandbox, monkeypatch, [
        AIMessage(content="", tool_calls=[call("read_file", "missing", file_path="/workspace/subtasks/sub_1/missing.md")]),
        AIMessage(content="缺少资料，需主任务补充"),
    ], limit=1)
    assert "剩余 0" in str(model.received[1][0].content)
    terminal = [event for event in events if event["status"] != "started"]
    assert len(terminal) == 1
    assert terminal[0]["status"] == "failed"
    assert terminal[0]["output_summary"]["executed_calls"] == 1


@pytest.mark.parametrize("limit", [6, 50])
def test_full_budget_of_sequential_calls_leaves_graph_steps_for_final_response(sandbox, monkeypatch, events, limit):
    responses = [AIMessage(content="", tool_calls=[call("write_file", f"write-{i}",
        file_path=f"/workspace/subtasks/sub_1/{i}.md", content=f"完整单元{i}")]) for i in range(limit)]
    responses.append(AIMessage(content="所有单元已保存，汇报核查结果"))
    backend, row, model = run_worker(sandbox, monkeypatch, responses, limit=limit)
    assert row["status"] == "completed", row["error"]
    assert row["result"] == "所有单元已保存，汇报核查结果"
    assert len(model.received) == limit + 1
    assert len(row["files"]) == limit + 1



def test_reply_search_survives_multiple_summaries(sandbox, monkeypatch, events):
    from langchain_core.outputs import ChatGeneration, ChatResult

    class SummaryModel(ToolModel):
        def _generate(self, messages, *args, **kwargs):
            if len(messages) == 1 and "文件覆盖" in messages[0].text:
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="已有部分依据"))])
            if len(self.received) == 8:
                last = messages[-1]
                assert any("近期新增结果" in m.text and "bocha_search" in m.text for m in messages[1:])
                assert "read_tool_result" in last.text and "深处证据" not in last.text
                self.received.append(list(messages))
                read = call("read_tool_result", "read-page", result_id=last.id, offset=1800)
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content="", tool_calls=[read]))])
            return super()._generate(messages, *args, **kwargs)

    def bocha_search(query: str) -> dict:
        """Search public sources."""
        return {"query": query, "count": 4, "results": [
            {"title": "示例", "snippet": "资料" * 380} for _ in range(3)
        ] + [{"title": "末项", "snippet": "补充" * 350 + "深处证据"}]}

    instructions = json.dumps({"version": 1, "delivery": "reply", "objective": "调查资料",
                               "outputs": [{"id": "facts", "acceptance": ["归纳结论"]}]})
    backend, queue, row = workspace_for(sandbox, instructions=instructions)
    assert backend.reply_only
    archive = backend.history_backend()
    assert archive.write(backend.directory + "/report.md", "拒绝").error
    assert backend.write(archive.directory + "/session_x.md", "拒绝").error
    config = settings(sandbox_enabled=True, subagent_max_tool_calls=12, agent_summary_trigger_tokens=1)
    runtime = AgentRuntime(config)
    runtime.sandbox_manager = sandbox.manager
    model = SummaryModel(responses=[
        AIMessage(content="", tool_calls=[call("bocha_search", str(i), query=f"调查主题{i}")])
        for i in range(8)
    ] + [AIMessage(content="已完成调查并整理全部结论")])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [bocha_search])
    worker = SubagentWorker(config, queue, runtime)
    worker.worker_id = "worker"
    asyncio.run(worker.execute(row))
    finished = queue.rows[row["task_id"]]
    assert finished["status"] == "completed", finished["error"]
    summaries = [e for e in events if e["event_name"] == "subagent.summary"]
    assert len(summaries) >= 2
    assert all(e["output_summary"]["archived"] for e in summaries)
    assert "调查主题0" in model.received[-1][0].text
    assert "深处证据" in model.received[-1][-1].text
    assert not finished.get("files")
