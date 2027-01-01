import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from deepagents.backends.state import StateBackend
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.active_context import context_stats
from app.agent_execution_guard import ExecutionGuard
from app.runtime import AgentRuntime
from app.summary_tools import read_tool_result
from test_subagents import settings


def pair(num, name, output, error=False, **args):
    return [AIMessage(content="", tool_calls=[dict(id=str(num), name=name, args=args)]),
            ToolMessage(content=output, name=name, tool_call_id=str(num),
                        status="error" if error else "success")]


def view(messages):
    model = FakeListChatModel(responses=["ok"])
    middleware = AgentRuntime(SimpleNamespace()).create_summary_middleware(model, StateBackend())
    request = ModelRequest(model=model, messages=messages, state={"messages": messages})
    return middleware._get_effective_messages(request)


def test_history_before_summary():
    raw = [HumanMessage(content="保留要求")]
    raw += pair(1, "write_file", "saved", file_path="/x", content="稿" * 9000)
    raw += pair(2, "read_file", "文" * 7000, file_path="/skills/x")
    raw += pair(3, "execute", "a" * 6000)
    raw += pair(4, "execute", "b" * 6000)
    result = view(raw)
    assert result[0] is raw[0] and result[-4:] == raw[-4:]
    assert result[1].tool_calls[0]["args"] == {"file_path": "/x"}
    assert len(raw[1].tool_calls[0]["args"]["content"]) == 9000
    assert len(result[4].text) <= 2000 and len(raw[4].text) == 7000
    assert result[3].tool_calls[0]["id"] == result[4].tool_call_id
    stats = context_stats([result])
    assert stats["chars"]["skill"] == len(result[4].text)
    assert stats["estimated_tokens"]["tool_args"] > 0 and "保留要求" not in str(stats)


def test_repair_view_retains_target_and_latest_error_within_budget(monkeypatch):
    from app.active_context import active_messages
    from app.config import Settings
    from app.summary_tools import _preview

    monkeypatch.setattr(Settings, "active_context_retain_chars", 6000)
    path = "/workspace/tv-evaluation/task-001/parts/meta.json"
    raw = pair(1, "execute", "meta.json 缺字段" * 220, True, command="x" * 600)
    raw += pair(2, "read_file", "待修复" * 1400, file_path=path)
    raw += pair(3, "ls", "ok") + pair(4, "ls", "ok")
    result = active_messages(raw, _preview, repair={"result_id": "1", "files": ["meta.json"]})
    assert result[1].text == raw[1].text and result[3].text == raw[3].text
    assert "command" not in result[0].tool_calls[0]["args"]
    assert len(raw[0].tool_calls[0]["args"]["command"]) == 600


def test_search_replay_and_original_pages():
    raw = []
    for i in range(13):
        hits = [dict(title=f"文章{j}", url=f"https://example.org/{j}", snippet="原文" * 400)
                for j in range(i, i+5)]
        raw += pair(i, "bocha_search", json.dumps(dict(results=hits), ensure_ascii=False))
    result = view(raw)
    assert sum(len(m.text) for m in result) < sum(len(m.text) for m in raw) / 3
    assert len(json.loads(result[-1].text)["results"][0]["snippet"]) == 240
    assert json.loads(result[1].text)["omitted_duplicates"] == 4
    runtime = SimpleNamespace(state={"messages": raw})
    assert "原文" * 400 in read_tool_result.func("0", runtime)


def test_only_superseded_records_are_retired():
    raw = pair(1, "write_todos", "old", todos=[{"content": "old"}])
    raw += pair(2, "execute", "old error", True, command="one")
    raw += pair(3, "execute", "other error", True, command="two")
    raw += pair(4, "execute", "ok", command="one")
    raw += pair(5, "write_todos", "new", todos=[{"content": "new"}])
    result = view(raw)
    assert "old" not in str(result[:4]) and "other error" in result[5].text
    assert result[-2:] == raw[-2:]


def test_phase_schema_and_validation(tmp_path):
    script = Path("skills/input-tv-evaluation/scripts/build_report.py").resolve()

    def run(*args):
        return json.loads(subprocess.check_output([sys.executable, script, *args], text=True))

    (tmp_path / "parts").mkdir()
    (tmp_path / "parts/sources.md").write_text("未核实")
    result = run(tmp_path, "--check")
    assert result["checked"] == ["sources.md"]
    stages = [run("--schema", stage) for stage in ("collection", "craft", "market", "score", "decision")]
    assert len(stages[0]) == 4
    assert set().union(*stages) == set(result["checked"] + result["missing"])
    assert run("--schema", "meta.json") == {"meta.json": stages[-1]["meta.json"]}


def test_new_evidence_does_not_reset_artifact_clock():
    guard = ExecutionGuard(settings(), None, active_skill_ids=["input-tv-evaluation"])
    root = "/workspace/tv-evaluation/task-001"
    command = f"python3 -X utf8 /skills/input-tv-evaluation/scripts/build_report.py {root} --check"
    report = json.dumps(dict(status="incomplete", missing=["meta.json"], checked=["sources.md"]))
    guard.observe(dict(name="execute", args=dict(command=command)),
                  ToolMessage(content=report+"\n[Command succeeded with exit code 0]", tool_call_id="1"))
    for i in range(20):
        guard.observe(dict(name="read_file", args=dict(offset=i)),
                      ToolMessage(content=str(i), tool_call_id=str(i)))
    assert guard.progress.stalled == 0
    assert "未记录新的成果" in guard.progress_context([], False)
    assert guard.progress.checked["checked"] == ["sources.md"]
    guard.observe(dict(name="write_file", args=dict(file_path=root + "/parts/meta.json")),
                  ToolMessage(content="saved", tool_call_id="write"))
    assert guard.progress.since_artifact == 0 and not guard.progress.checked


def test_remote_skill_mount_instruction():
    model = FakeListChatModel(responses=["ok"])
    middleware = AgentRuntime(SimpleNamespace()).create_summary_middleware(model, StateBackend())
    system = SystemMessage(content="独立 AGS 沙箱\nVirtual mounts without a host path mapping "
                                   "(not accessible from the shell):\n- `/skills/`\n- `/state/`")
    request = ModelRequest(model=model, system_message=system, messages=[], state={})
    text = middleware._sandbox_view(request).system_message.text
    assert "/skills/" not in text and "/state/" in text and "/skills/" in system.text


def test_completed_collection_and_replaced_check():
    from app.active_context import active_messages
    from app.summary_tools import _preview

    path = "/skills/input-tv-evaluation/references/stage1-collection-spec.md"
    command = "python3 /skills/input-tv-evaluation/scripts/build_report.py /workspace/tv-evaluation/x --check"
    raw = pair(0, "read_file", "正文" * 1200, file_path=path)
    raw += pair(1, "execute", "过期缺口", command=command)
    raw += pair(2, "execute", "新结果", command=command)
    checked = ["basic_info.json", "character_map.json", "character_relations.md", "scene_dissection.md"]
    result = active_messages(raw, _preview, checked=checked)
    assert len(result[1].text) <= 360 and len(view(raw)[1].text) == 1200
    assert "过期缺口" not in result[3].text and result[5].text == "新结果"


def test_schema_lookup_alone_does_not_require_publication():
    guard = ExecutionGuard(settings(), None, active_skill_ids=["input-tv-evaluation"])
    command = "python3 -X utf8 /skills/input-tv-evaluation/scripts/build_report.py --schema collection"
    guard.observe(dict(name="execute", args=dict(command=command)), ToolMessage(content="{}", tool_call_id="1"))
    guard.check_delivery()


def test_old_tasks_keep_distinct_non_dispatchable_receipts():
    import pytest
    from app.task_contract import parse_task_contract

    calls, replies = [], []
    for i in range(4):
        description = json.dumps(dict(version=1, objective="按提取卡分析" * 65,
            outputs=[dict(id=f"chunk_{i}", path=f"{i}.json", acceptance=["完整"])]), ensure_ascii=False)
        calls.append(dict(name="task", id=f"call_{i}", args=dict(description=description, subagent_type="general-purpose")))
        replies.append(ToolMessage(name="task", tool_call_id=f"call_{i}", content=json.dumps(
            dict(task_id=f"sub_{i}", status="failed" if i == 3 else "completed"))))
    raw = [AIMessage(content="", tool_calls=calls), *replies, *pair(6, "ls", "ok"), *pair(7, "ls", "ok")]
    history = view(raw)
    assert len({x["args"]["description"] for x in history[0].tool_calls}) == 4
    for i, item in enumerate(history[0].tool_calls):
        text = item["args"]["description"]
        assert item["id"] == history[i+1].tool_call_id
        assert f"chunk_{i}" in text and f"sub_{i}" in text and "历史参数共" not in text
        assert ("failed" if i == 3 else "completed") in text
        with pytest.raises(ValueError, match="历史"):
            parse_task_contract(text)
        assert parse_task_contract(raw[0].tool_calls[i]["args"]["description"]).outputs[0].id == f"chunk_{i}"
    assert view(raw[:-2])[0] is raw[0]


def test_short_structured_tasks_remain_distinct_across_batches():
    from app.task_contract import TASK_HISTORY_PREFIX

    raw = []
    for batch in range(2):
        calls = []
        replies = []
        for i in range(4):
            key = f"chunk_{batch}_{i}"
            description = json.dumps(dict(version=1, objective="extract",
                outputs=[dict(id=key, path=f"{key}.json", acceptance=["complete"])]))
            calls.append(dict(name="task", id=key, args=dict(description=description)))
            replies.append(ToolMessage(tool_call_id=key, content=json.dumps(dict(status="completed", task_id=key))))
        raw += [AIMessage(content="", tool_calls=calls), *replies]
    history = view(raw + pair(9, "ls", "ok") + pair(10, "ls", "ok"))
    for batch, message in enumerate((history[0], history[5])):
        refs = [json.loads(c["args"]["description"].removeprefix(TASK_HISTORY_PREFIX)) for c in message.tool_calls]
        assert {r["batch_id"] for r in refs} == {f"chunk_{batch}_0"}
        assert [r["units"] for r in refs] == [[f"chunk_{batch}_{i}"] for i in range(4)]


def test_compacted_parallel_writes_become_records_only_in_final_view():
    from app.request_view import operation_records

    first = pair(1, "write_file", "saved", file_path="/workspace/x", content="稿" * 400)
    second = pair(2, "edit_file", "ok", file_path="/workspace/y", old_string="甲", new_string="乙")
    first[0].tool_calls.extend(second[0].tool_calls)
    raw = first + second[1:] + pair(3, "ls", "ok") + pair(4, "ls", "ok")
    compact = view(raw)
    assert len(compact) == len(raw)
    result = operation_records(compact)
    assert not result[0].tool_calls and result[1:] == raw[3:]
    assert "/workspace/x" in result[0].text and "400" in result[0].text
    assert all(token not in result[0].text for token in ("历史参数共", "稿", "甲", "乙"))
    assert raw[0].tool_calls[0]["args"]["content"] == "稿" * 400
