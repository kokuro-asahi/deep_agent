"""Typed tool validation and actual PDF rendering through a local sandbox."""

import asyncio
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.skill_tools import SkillToolRegistry, _load_module
from sandbox_helpers import sandbox
from test_subagents import ToolModel, settings


ROOT = Path(__file__).resolve().parents[1]
StoryReport = _load_module(ROOT / "skills/input-lab-story-scoring/scripts/schema.py").StoryReport
submit_story_report, = SkillToolRegistry(settings(agent_filesystem_root=str(ROOT))).tools_for(("input-lab-story-scoring",))
SCOPE = dict(user_id="alice", thread_id="chat", run_id="report-run")


@pytest.fixture
def report_data():
    data = json.loads((ROOT / "skills/input-lab-story-scoring/assets/sample-report.json").read_text())
    data.pop("fixture")
    return data


@pytest.fixture
def submission(sandbox, monkeypatch):
    pytest.importorskip("reportlab")
    pytest.importorskip("pypdf")
    from app.runtime import runtime

    sandbox.config.agent_filesystem_root = str(ROOT)
    monkeypatch.setattr(runtime, "get_sandbox_manager", lambda: sandbox.manager)
    monkeypatch.setattr("app.structured_files.execution_scope", lambda: SCOPE)
    sandbox.tool = StructuredTool.from_function(submit_story_report)
    return sandbox


def local_path(submission, path):
    handle = next(iter(submission.provider.handles.values()))
    return handle.directory / path.removeprefix("/workspace/")


def test_tool_schema_exposes_nested_fields_and_is_opt_in():
    registry = SkillToolRegistry(settings(agent_filesystem_root=str(ROOT)))
    assert not registry.tools_for(())
    tool, = registry.tools_for(("input-lab-story-scoring",))
    schema = convert_to_openai_tool(tool)["function"]["parameters"]
    report = schema["properties"]["report"]
    assert report["type"] == "object" and report["additionalProperties"] is False
    assert report["properties"]["dimensions"]["required"] == [f"D{i:02}" for i in range(1, 11)]
    assert report["properties"]["dimensions"]["properties"]["D01"]["properties"]["score"]["anyOf"][0]["multipleOf"] == 0.1
    assert set(schema["properties"]) == {"report"}  # No model-supplied identity, shell or output paths.


@pytest.mark.parametrize("change", [
    lambda d: d["dimensions"].pop("D05"),
    lambda d: d["dimensions"]["D01"].update(score=5.1),
    lambda d: d["dimensions"]["D01"].update(score=3.45),
    lambda d: d["dimensions"]["D01"].update(score=True),
    lambda d: d["dimensions"]["D01"].update(evidence=[]),
    lambda d: d["dimensions"]["D01"].pop("impact"),
    lambda d: d["dimensions"]["D01"].update(score=None),
    lambda d: d.update(fixture=True),
    lambda d: d.update(mode="partial"),
    lambda d: d["strengths"][0].update(dimensions=["D01", "D01"]),
    lambda d: d["strengths"][0].update(dimensions=["D11"]),
    lambda d: d["project"].update(title="  "),
    lambda d: d.update(conclusion={}),
])
def test_invalid_report_is_rejected_before_sandbox_access(report_data, change, monkeypatch):
    monkeypatch.setattr("app.structured_files.execution_scope", lambda: pytest.fail("Invalid data reached sandbox"))
    change(report_data)
    with pytest.raises(ValidationError):
        submit_story_report(report_data)


@pytest.mark.parametrize("mode", ["full", "partial"])
def test_typed_submission_serializes_chinese_and_renders_real_pdf(submission, report_data, mode):
    from pypdf import PdfReader

    if mode == "partial":
        report_data.update(mode="partial", screenplay_check={"status": "partial", "basis": "只收到前半稿"})
        report_data["project"]["scope"] = "缺少高潮与结尾"
        for key in ("D08", "D09", "D10"):
            report_data["dimensions"][key].update(score=None, evidence=[])
    report_data["project"]["title"] = '薄肌"；$(echo 不执行)'
    result = submission.tool.invoke({"report": report_data})
    assert result["status"] == "succeeded", result
    saved = json.loads(local_path(submission, result["input_path"]).read_text())
    assert saved == StoryReport.model_validate(report_data).renderer_data()
    assert Path(result["path"]).name == '薄肌_；$(echo 不执行)－电影剧本故事质量评分报告.pdf'
    pdf = PdfReader(local_path(submission, result["path"]))
    assert len(pdf.pages) == result["pages"] > 1
    text = "".join(page.extract_text() or "" for page in pdf.pages)
    assert "薄肌" in text and "逐项诊断" in text
    manifest = json.loads(local_path(submission, result["manifest_path"]).read_text())
    assert manifest == {"version": 1, "files": [{"path": str(local_path(submission, result["path"]))}]}
    assert result["total_score"] == ("66.9" if mode == "full" else None)
    assert (result["grade"] is None) == (mode == "partial")
    if mode == "full":
        original = local_path(submission, result["path"]).read_bytes()
        repeated = submission.tool.invoke({"report": report_data})
        assert repeated["status"] == "succeeded" and repeated["path"] != result["path"]
        assert local_path(submission, result["path"]).read_bytes() == original
        assert len(submission.provider.created) == 1


def test_render_failure_retains_valid_data_and_does_not_claim_delivery(submission, report_data, monkeypatch):
    run = submission.provider.run

    def fail_render(handle, command, **kwargs):
        if "render_report.py" in command:
            return SimpleNamespace(exit_code=1, stdout="", stderr="ModuleNotFoundError: reportlab")
        return run(handle, command, **kwargs)

    monkeypatch.setattr(submission.provider, "run", fail_render)
    result = submission.tool.invoke({"report": report_data})
    assert result["status"] == "failed" and "reportlab" in result["error"]
    assert json.loads(local_path(submission, result["input_path"]).read_text())["dimensions"]["D01"]["score"] == 3.8
    assert not ({"path", "manifest_path", "files"} & result.keys())


def test_report_directory_cannot_escape_workspace(submission, report_data, tmp_path):
    with submission.manager.operation(SCOPE) as handle:
        outside = tmp_path / "outside"
        outside.mkdir()
        (handle.directory / "story-scoring").symlink_to(outside, target_is_directory=True)
    result = submission.tool.invoke({"report": report_data})
    assert result["status"] == "failed"
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("stream", [False, True])
def test_native_agent_corrects_invalid_fields_and_finishes_without_json_file_tools(
    submission, report_data, monkeypatch, stream,
):
    from app.agent import AgentClient
    from app.runtime import AgentRuntime

    invalid = deepcopy(report_data)
    invalid["dimensions"].pop("D05")
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[dict(name="submit_story_report", id="invalid", args={"report": invalid})]),
        AIMessage(content="", tool_calls=[dict(name="submit_story_report", id="valid", args={"report": report_data})]),
        AIMessage(content="报告已生成，等待核验与发布"),
    ])
    config = settings(agent_filesystem_root=str(ROOT), subagents_enabled=False, sandbox_enabled=False)
    runtime = AgentRuntime(config)
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.agent.runtime", runtime)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: SkillToolRegistry(config).tools_for(skills))
    client = AgentClient(config)

    async def run():
        args = ([{"role": "user", "content": "评分"}], "alice", "chat", 1, ["input-lab-story-scoring"])
        if stream:
            events = [event async for event in client.astream_events(*args)]
            assert "".join(event["text"] for event in events if event["type"] == "text") == "报告已生成，等待核验与发布"
        else:
            assert (await client.ainvoke(*args))["message"] == "报告已生成，等待核验与发布"

    asyncio.run(run())
    callbacks = [m for m in model.received[-1] if m.type == "tool"]
    assert len(callbacks) == 2
    assert callbacks[0].status == "error" and "D05" in callbacks[0].text
    assert json.loads(callbacks[1].text)["status"] == "succeeded"
    files = list(next(iter(submission.provider.handles.values())).directory.glob("story-scoring/*/*.json"))
    assert len(files) == 2  # Only the corrected report JSON and renderer manifest.


def test_report_tool_is_not_offered_to_isolated_children(monkeypatch):
    from app.runtime import AgentRuntime

    runtime = AgentRuntime(settings(agent_filesystem_root=str(ROOT)))
    monkeypatch.setattr(runtime, "create_model", lambda: ToolModel(responses=[AIMessage(content="完成")]))
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [submit_story_report] if skills else [])
    assert runtime.deep_agent_kwargs(active_skill_ids=("input-lab-story-scoring",), child=True)["tools"] == []
