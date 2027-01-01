import json
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from app.long_document import DocumentError
from app.long_writing import write_document, writing_tool
from test_long_document import Workspace


class Writer:
    def __init__(self, flag=False):
        self.calls = []
        self.flag = flag

    def invoke(self, messages, config):
        assert "nostream" in config["tags"]
        task = json.loads(messages[1][1])
        self.calls.append(task)
        if "number" not in task and ("draft" in task or "milestones" in task):
            data = dict(issues=[])
        elif "number" not in task:
            data = dict(sections=["甲离开", "乙寻找", "重逢"])
        elif "draft" in task:
            data = dict(issues=["缺少过渡"] if self.flag and task["number"] == 2 else [])
        else:
            i = task["number"]
            if i > 1:
                assert task["state"] == f"状态{i-1}"
                assert task["previous_end"].endswith(str(i-1))
            data = dict(body="正文"*60 + str(i), state=f"状态{i}")
        return AIMessage(content=json.dumps(data, ensure_ascii=False))


def test_resume_across_review_and_merge():
    ws, model = Workspace(""), Writer()
    first = write_document(ws, model, brief="故事", target_chars=120, max_calls=2)
    assert first["status"] == "partial" and first["stage"] == "review"
    assert not any(p.endswith("draft.md") for p in ws.files)
    run = writing_tool(ws, model, 50000)
    result = run.invoke(dict(job_id=first["job_id"]))
    assert result["status"] == "completed" and len(model.calls) == 8
    assert ws.files[result["draft_path"]].decode() == "\n\n".join("正文"*60+str(n) for n in (1,2,3))+"\n"
    assert json.loads(ws.files[result["manifest_path"]])["files"][0]["path"] == result["draft_path"]
    assert run.invoke(dict(job_id=result["job_id"])) == result and len(model.calls) == 8


def test_review_blocks_release():
    ws, model = Workspace(""), Writer(flag=True)
    result = write_document(ws, model, "剧本", ["开头", "结尾"], target_chars=120)
    assert result["status"] == "needs_revision"
    assert "manifest_path" not in result
    assert json.loads(ws.files[result["review_path"]])["issues"][0]["section"] == 2
    with pytest.raises(DocumentError):
        write_document(ws, model, job_id="../abc")
    with pytest.raises(DocumentError):
        write_document(ws, model, "改稿", ["首场","首场"])


def test_skill_routes():
    for p in Path("skills").glob("*/SKILL.md"):
        if p.parent.name in ("input-character-evaluation", "input-script-evaluation", "input-tv-evaluation",
                             "input-lab-audit", "input-lab-screenwriting", "input-lab-story-scoring"):
            content = p.read_text()
            assert "process_long_document" in content and "read_document_evidence" in content
    assert "generate_long_document" in Path("skills/input-lab-screenwriting/SKILL.md").read_text()
    assert "workflow.py split" in Path("skills/小说改编开发助手/SKILL.md").read_text()


def test_long_job_limits_calls_keeps_previous_sections_and_uses_milestones():
    ws, model = Workspace(""), Writer()
    sections = [f"第{i}节" for i in range(60)]
    result = write_document(ws, model, "长稿", sections, target_chars=120, context_limit=9000)
    for _ in range(10):
        assert result["status"] == "partial"
        result = write_document(ws, model, job_id=result["job_id"], context_limit=9000)
    assert len(model.calls) == 121
    assert result["review_scope"] == "milestones" and result["status"] == "completed"
    assert len(ws.files[result["draft_path"]].decode().strip().split("\n\n")) == 60
    ws.files[result["draft_path"]] = b"hand edited"
    with pytest.raises(DocumentError, match="修订"):
        write_document(ws, model, job_id=result["job_id"], context_limit=9000)
    assert ws.files[result["draft_path"]] == b"hand edited"


def test_invalid_response_only_retries_current_node():
    class Recover(Writer):
        def invoke(self, messages, config):
            if len(self.calls) == 2:
                self.calls.append("bad response")
                return AIMessage(content="invalid")
            return super().invoke(messages, config)
    model = Recover()
    result = write_document(Workspace(""), model, "故事", ["开头", "结尾"], target_chars=120)
    assert result["status"] == "completed" and len(model.calls) == 6


def test_unstructured_review_is_never_a_pass():
    class OtherReview(Writer):
        def invoke(self, messages, config):
            payload = json.loads(messages[1][1])
            if "draft" in payload:
                return AIMessage(content='{"issues":[{"problem":"时间线矛盾"}]}' if "number" in payload else "未知格式")
            return super().invoke(messages, config)
    ws = Workspace("")
    result = write_document(ws, OtherReview(), "剧本", ["开始","结束"], target_chars=120)
    report = ws.files[result["review_path"]].decode()
    assert "时间线矛盾" in report and "未知格式" in report
    assert "manifest_path" not in result and result["status"] == "needs_revision"


def test_resume_pointer_in_next_turn():
    from app.agent_execution_guard import ExecutionGuard, ExecutionMiddleware, current_guard
    from app.config import Settings
    from langchain_core.messages import ToolMessage
    guard = ExecutionGuard(Settings(), None, active_skill_ids=[])
    job_id = "f" * 24
    payload = dict(job_id=job_id, status="partial", stage="write", completed_sections=6, total_sections=60)
    guard.observe(dict(name="generate_long_document", args={}, id="draft"),
                  ToolMessage(content=json.dumps(payload), tool_call_id="draft"))
    next_guard = ExecutionGuard(Settings(), None, active_skill_ids=[])
    token = current_guard.set(next_guard)
    try:
        ExecutionMiddleware().before_model({"task_progress": guard.progress.snapshot([])}, None)
        assert job_id in next_guard.progress_context([], False)
    finally:
        current_guard.reset(token)
