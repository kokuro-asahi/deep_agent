"""File and reply contracts carried by the native task description."""

import re
from pathlib import PurePosixPath
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator


def _resume_placeholder(text):
    return text.strip(" \t\r\n.!。！…").casefold() in {
        "resume", "resumed", "continue", "继续", "继续执行", "续做", "接着做",
    }


class TaskInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    path: str
    purpose: str = ""
    required: bool = True

    @field_validator("path")
    @classmethod
    def input_path(cls, value):
        path = PurePosixPath(value)
        skill_file = (path.is_relative_to("/skills") and len(path.parts) >= 4
                      and not value.endswith("/"))
        if (not (path.is_relative_to("/workspace") or skill_file)
                or str(path) == "/workspace" or ".." in path.parts or "\\" in value
                or str(path) != value.rstrip("/") or any(ord(c) < 32 for c in value)):
            raise ValueError("输入必须是 /workspace 内的文件或目录，或 /skills/<技能ID>/ 下的已启用技能文件")
        return value


class TaskOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str = Field(min_length=1)
    path: str | None = None
    acceptance: list[str] = Field(min_length=1)

    @field_validator("path")
    @classmethod
    def relative_path(cls, value):
        if value is None:
            return None
        value = value.removeprefix("./")
        if value == "无文件交付":
            raise ValueError("仅回复任务请设置 delivery=reply 并省略 path")
        path = PurePosixPath(value)
        if (path.is_absolute() or ".." in path.parts or str(path) in {".", ""}
                or str(path) != value or "\\" in value or any(ord(c) < 32 for c in value)):
            raise ValueError("交付文件必须是任务成果目录内的相对路径")
        if path.parts[0] in {"progress.json", "final_response.md", ".internal"}:
            raise ValueError(
                f"{path.parts[0]} 是系统保留路径，不能列入 outputs。"
                "系统自动创建 progress.json，若需另交业务进度，请改用 coverage.json 等独立文件名"
            )
        return value


class TaskContract(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    version: Literal[1]
    delivery: Literal["file", "reply"] = "file"
    objective: str = Field(min_length=1)
    background: str = ""
    inputs: list[TaskInput] = Field(default_factory=list)
    outputs: list[TaskOutput] = Field(min_length=1)
    constraints: list[str] = Field(default_factory=list)
    task_tools: list[Literal["bocha_search", "get_current_time", "generate_image"]] = Field(
        default_factory=list, validation_alias=AliasChoices("task_tools", "writer_tools")
    )
    resume: str = ""

    @model_validator(mode="before")
    @classmethod
    def legacy_reply(cls, data):
        # Older dispatches used a literal placeholder for a single text result.
        if isinstance(data, dict) and "delivery" not in data:
            outputs = data.get("outputs")
            if (isinstance(outputs, list) and len(outputs) == 1 and isinstance(outputs[0], dict)
                    and str(outputs[0].get("path")).strip() == "无文件交付"):
                return {**data, "delivery": "reply", "outputs": [{**outputs[0], "path": None}]}
        return data

    @model_validator(mode="after")
    def validate_delivery(self):
        if _resume_placeholder(self.objective):
            raise ValueError("续做必须描述本批目标和剩余工作")
        if self.delivery == "reply":
            if len(self.outputs) != 1 or self.outputs[0].path is not None:
                raise ValueError("仅回复任务须列一个不含文件路径的交付物")
        elif any(item.path is None for item in self.outputs):
            raise ValueError("文件任务的每个交付物都必须有路径")
        for values in ([item.id for item in self.outputs], [item.path for item in self.outputs]):
            if len(values) != len(set(values)):
                raise ValueError("交付物 ID 和路径不能重复")
        return self


TASK_HISTORY_PREFIX = "[历史任务索引]"
HISTORY_ARGUMENT = re.compile(r"…\[历史参数共\d+字符，已缩略\]")


def is_task_history(text):
    """A model can replay a display-only reference, including a legacy clipped prompt."""
    if not isinstance(text, str):
        return False
    text = text.strip()
    return TASK_HISTORY_PREFIX in text or bool(HISTORY_ARGUMENT.search(text))


def parse_task_contract(description):
    """Legacy prose remains supported; JSON descriptions opt into validation."""
    if not isinstance(description, str):
        raise ValueError("子任务说明必须是字符串")
    text = description.strip()
    if is_task_history(text):
        raise ValueError("历史任务索引或缩略参数不能派发，请核对已完成单元，使用完整原始模板")
    if text.startswith("```json\n") and text.endswith("```"):
        text = text[8:-3].strip()
    if not text or _resume_placeholder(text):
        raise ValueError("缺少有效子任务说明，续做时请提供目标、前序材料和剩余工作")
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
    if not isinstance(progress, dict):
        raise ValueError("缺少有效的 progress.json，无法确认交付范围")
    if contract is None:
        # Prose tasks have no declared IDs, but explicit blockers still apply.
        if progress.get("remaining") or progress.get("blockers"):
            raise ValueError("子任务尚有剩余工作或阻塞，请检查 progress.json")
        return
    expected = {item.id: directory + "/" + item.path for item in contract.outputs}
    saved = {item["path"]: item.get("size_bytes", 0) for item in files}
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


def check_task_reply(result, *, required=True):
    text = result.strip()
    if not required and not text:
        return
    if not text or _resume_placeholder(text):
        raise ValueError("子任务缺少有效的最终回复")
    if text.casefold().startswith("[blocked]"):
        raise ValueError("子任务报告阻塞，请查看回复并补齐所需材料")


def task_handoff(task):
    if not task.get("instructions"):
        return None
    try:
        contract = parse_task_contract(task["instructions"])
    except ValueError:
        # A queued invalid task can still return its failure to the parent.
        if task.get("status") == "failed":
            return None
        raise
    if contract is None:
        return None
    if contract.delivery == "reply":
        return {
            "delivery": "reply",
            "outputs": [contract.outputs[0].model_dump(exclude_none=True)],
            "review_required": True,
        }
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
