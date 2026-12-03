"""Reusable file-task contracts carried by the native task description."""

from pathlib import PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    path: str
    purpose: str = ""
    required: bool = True

    @field_validator("path")
    @classmethod
    def workspace_path(cls, value):
        path = PurePosixPath(value)
        if (not path.is_absolute() or not path.is_relative_to("/workspace")
                or str(path) == "/workspace" or ".." in path.parts or "\\" in value
                or str(path) != value.rstrip("/") or any(ord(c) < 32 for c in value)):
            raise ValueError("输入必须是 /workspace 内的明确文件或目录路径")
        return value


class TaskOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1)
    path: str
    acceptance: list[str] = Field(min_length=1)

    @field_validator("path")
    @classmethod
    def relative_path(cls, value):
        path = PurePosixPath(value)
        if (path.is_absolute() or ".." in path.parts or str(path) in {".", ""}
                or str(path) != value or "\\" in value or any(ord(c) < 32 for c in value)
                or path.parts[0] in {"progress.json", "final_response.md", ".internal"}):
            raise ValueError("交付文件必须是任务成果目录内的相对路径")
        return value


class TaskContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: Literal[1]
    objective: str = Field(min_length=1)
    background: str = ""
    inputs: list[TaskInput] = Field(default_factory=list)
    outputs: list[TaskOutput] = Field(min_length=1)
    constraints: list[str] = Field(default_factory=list)
    resume: str = ""

    @model_validator(mode="after")
    def unique_outputs(self):
        for values in ([item.id for item in self.outputs], [item.path for item in self.outputs]):
            if len(values) != len(set(values)):
                raise ValueError("交付物 ID 和路径不能重复")
        return self


def parse_task_contract(description):
    """Legacy prose remains supported; JSON descriptions opt into validation."""
    text = description.strip()
    if text.startswith("```json\n") and text.endswith("```"):
        text = text[8:-3].strip()
    if not text.startswith("{"):
        return None
    try:
        return TaskContract.model_validate_json(text)
    except ValidationError as exc:
        details = "; ".join(".".join(map(str, e["loc"])) + ": " + e["msg"] for e in exc.errors())
        raise ValueError("子任务模板无效：" + details) from None


def subagent_tool_limit(settings):
    value = getattr(settings, "subagent_max_tool_calls", None)
    return settings.max_tool_calls if value is None else value


def check_task_progress(contract, directory, files, progress):
    """Verify self-reported coverage and saved files, not semantic quality."""
    expected = {item.id: directory + "/" + item.path for item in contract.outputs}
    saved = {item["path"]: item.get("size_bytes", 0) for item in files}
    if not isinstance(progress, dict):
        raise ValueError("缺少有效的 progress.json，无法确认交付范围")
    completed, remaining = progress.get("completed"), progress.get("remaining")
    if (not isinstance(completed, list) or not isinstance(remaining, list)
            or not all(isinstance(item, str) for item in completed + remaining)
            or len(completed + remaining) != len(set(completed + remaining))
            or set(completed + remaining) != set(expected)):
        raise ValueError("progress.json 必须将全部交付物 ID 分为 completed 和 remaining")
    missing = [key for key in completed if not saved.get(expected[key])]
    if missing:
        raise ValueError("声明完成的交付文件缺失或为空：" + ", ".join(missing))
    if remaining or progress.get("blockers"):
        raise ValueError("子任务尚未完成；请读取 progress.json 与已保存文件后按原标准续做")


def task_handoff(task):
    contract = parse_task_contract(task.get("instructions", ""))
    if contract is None:
        return None
    directory = "/workspace/subtasks/" + task["task_id"]
    saved = {item["path"]: item.get("size_bytes", 0) for item in task.get("files", [])}
    expected = [dict(id=item.id, path=directory + "/" + item.path, acceptance=item.acceptance)
                for item in contract.outputs]
    checkpoint = directory + "/progress.json"
    return {
        "outputs": [{**item, "saved": bool(saved.get(item["path"]))} for item in expected],
        "progress_path": checkpoint if checkpoint in saved else None,
        "review_required": True,
    }
