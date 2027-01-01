"""Exercise the current typed skill inputs and sandbox rendering."""

from copy import deepcopy
import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import ValidationError

from app.skill_tools import SkillToolRegistry
from sandbox_helpers import sandbox
from test_subagents import ToolModel, settings


ROOT = Path(__file__).resolve().parents[1]
REGISTRY = SkillToolRegistry(settings(agent_filesystem_root=str(ROOT)))
submit_film_audit, = REGISTRY.tools_for(("input-lab-audit",))
submit_presentation, = REGISTRY.tools_for(("ppt-generation",))
CASES = {
    "audit": ("input-lab-audit", submit_film_audit, "report", "input-lab-audit"),
    "ppt": ("ppt-generation", submit_presentation, "presentation", "ppt-generation"),
}
SCOPE = dict(user_id="alice", thread_id="chat", run_id="submission-run")


def payload(kind):
    if kind == "ppt":
        return dict(title="季度汇报", theme="forest", slides=[
            dict(layout="cover", title="季度汇报"), dict(title="成果", bullets=["完成主要目标"], notes="讲解备注"),
        ])
    return json.loads((ROOT / "skills" / CASES[kind][3] / "examples/report-data.json").read_text())


@pytest.fixture
def submissions(sandbox, monkeypatch):
    from app.runtime import runtime

    sandbox.config.agent_filesystem_root = str(ROOT)
    sandbox.config.ppt_preview_enabled = False
    monkeypatch.setattr(runtime, "get_sandbox_manager", lambda: sandbox.manager)
    monkeypatch.setattr("app.structured_files.execution_scope", lambda: SCOPE)
    initialize = sandbox.provider.initialize

    def initialize_local_sandbox(handle, files):
        initialize(handle, files)
        script = handle.skills_directory / "ppt-generation/scripts/render.py"
        if script.exists():
            # The local transport maps /workspace to a temporary directory.
            # Give the standalone script the same root for its containment check.
            script.write_text(script.read_text().replace('"/workspace"', repr(str(handle.directory))))

    monkeypatch.setattr(sandbox.provider, "initialize", initialize_local_sandbox)
    return sandbox


def local_path(state, path):
    handle = next(iter(state.provider.handles.values()))
    return handle.directory / path.removeprefix("/workspace/")


@pytest.mark.parametrize("kind", CASES)
def test_registration_exposes_typed_data_only_for_selected_skill(kind):
    skill, function, argument, _ = CASES[kind]
    registry = SkillToolRegistry(settings(agent_filesystem_root=str(ROOT)))
    assert registry.tools_for(()) == []
    tool, = registry.tools_for((skill,))
    assert tool.__name__ == function.__name__
    schema = convert_to_openai_tool(tool)["function"]["parameters"]
    assert set(schema["properties"]) == {argument}
    assert schema["properties"][argument]["type"] == "object"
    assert schema["properties"][argument]["additionalProperties"] is False


@pytest.mark.parametrize("kind,change", [
    ("audit", lambda d: d["risks"][0].update(severity=True)),
    ("audit", lambda d: d["risks"][0]["basis"][0].update(source="MISSING")),
    ("audit", lambda d: d["risks"][0]["evidence"][0].update(location="第 12 行")),
    ("audit", lambda d: d.update(source_check_date="2099-01-01")),
    ("audit", lambda d: d.update(coverage="unreadable")),
    ("audit", lambda d: d["sources"].append(deepcopy(d["sources"][0]))),
    ("ppt", lambda d: d.update(slides=[])),
    ("ppt", lambda d: d["slides"][0].update(layout="image")),
    ("ppt", lambda d: d["slides"][0].update(bullets=["要点"] * 7)),
    ("ppt", lambda d: d.update(unexpected=True)),
])
def test_invalid_arguments_never_reach_sandbox(kind, change, monkeypatch):
    monkeypatch.setattr("app.structured_files.execution_scope", lambda: pytest.fail("Invalid input reached sandbox"))
    data = payload(kind)
    change(data)
    with pytest.raises(ValidationError):
        CASES[kind][1](data)


@pytest.mark.parametrize("kind", CASES)
def test_real_render_keeps_scores_files_and_previous_versions(submissions, kind):
    if kind != "ppt":
        pytest.importorskip("reportlab")
        pytest.importorskip("pypdf")
    skill, function, argument, _ = CASES[kind]
    data = payload(kind)
    tool = StructuredTool.from_function(function)
    result = tool.invoke({argument: data})
    assert result["status"] == "succeeded", result
    saved = json.loads(local_path(submissions, result["input_path"]).read_text())
    assert saved["title"] == data["title"]
    if kind == "ppt":
        from pptx import Presentation

        file = result["files"][0]
        path = file["path"]
        deck = Presentation(local_path(submissions, path))
        assert len(deck.slides) == file["slide_count"] == 2
        assert deck.slides[1].notes_slide.notes_text_frame.text.strip() == "讲解备注"
        assert file["theme"] == "forest"
    else:
        from pypdf import PdfReader

        path = result["path"]
        assert Path(path).name == data["title"] + "－电影剧本内容合规审核报告.pdf"
        assert result["files"] == [{"path": path}]
        assert Path(result["manifest_path"]) == Path(path).with_suffix(".manifest.json")
        pdf = PdfReader(local_path(submissions, path))
        assert len(pdf.pages) == result["pages"] > 1
        text = "".join(page.extract_text() or "" for page in pdf.pages)
        assert data["title"] in text
        assert result["total_score"] == "1.9" and result["grade"] == "低风险"
    before = local_path(submissions, path).read_bytes()
    assert local_path(submissions, result["manifest_path"]).is_file()
    repeated = tool.invoke({argument: data})
    assert repeated["status"] == "succeeded" and repeated["input_path"] != result["input_path"]
    assert local_path(submissions, path).read_bytes() == before


def test_partial_and_unreadable_audits_keep_null_total(submissions):
    pytest.importorskip("reportlab")
    for coverage in ("partial", "unreadable"):
        data = payload("audit")
        data["coverage"] = coverage
        data["source_check_date"] = None
        if coverage == "unreadable":
            data["risks"] = []
        result = submit_film_audit(data)
        assert result["status"] == "succeeded", result
        assert result["coverage"] == coverage and result["total_score"] is None
        assert json.loads(local_path(submissions, result["input_path"]).read_text())["source_check_date"] is None


@pytest.mark.parametrize("kind", CASES)
def test_agent_can_correct_invalid_arguments_and_continue(submissions, monkeypatch, kind):
    from app.runtime import AgentRuntime

    if kind != "ppt":
        pytest.importorskip("reportlab")
    skill, function, argument, _ = CASES[kind]
    invalid = payload(kind)
    invalid.pop("title")
    model = ToolModel(responses=[
        AIMessage(content="", tool_calls=[dict(name=function.__name__, id="bad", args={argument: invalid})]),
        AIMessage(content="", tool_calls=[dict(name=function.__name__, id="good", args={argument: payload(kind)})]),
        AIMessage(content="文件已生成，接下来核对并交付"),
    ])
    runtime = AgentRuntime(settings(agent_filesystem_root=str(ROOT), subagents_enabled=False))
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: SkillToolRegistry(runtime.settings).tools_for(skills))
    graph = runtime.get_agent([skill])
    result = graph.invoke({"messages": [{"role": "user", "content": "生成文件"}]},
                          {"configurable": {"thread_id": "test"}})
    assert result["messages"][-1].content == "文件已生成，接下来核对并交付"
    callbacks = [m for m in result["messages"] if m.type == "tool"]
    assert callbacks[0].status == "error"
    assert json.loads(callbacks[1].content)["status"] == "succeeded"


def test_first_presentation_uploads_entire_session_selection(submissions):
    from app.sandbox.skill_packages import preflight_skills

    submissions.config.ppt_generation_enabled = True
    submissions.guard(SCOPE).skill_upload = preflight_skills(
        submissions.config, ["ppt-generation", "input-lab-story-scoring"]
    )
    result = StructuredTool.from_function(submit_presentation).invoke({"presentation": payload("ppt")})
    assert result["status"] == "succeeded", result
    with submissions.manager.operation(SCOPE) as handle:
        assert (handle.skills_directory / "input-lab-story-scoring/scripts/render_report.py").is_file()
        assert (handle.skills_directory / "ppt-generation/runtime.json").is_file()
        assert not (handle.skills_directory / "input-lab-audit").exists()
