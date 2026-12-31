"""Expand a single extraction request before the graph schedules native tasks."""

import json
from pathlib import PurePosixPath
from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.tools import tool

from app.task_contract import parse_task_contract


@tool
def batch_task(work_dir: str = "/workspace/novel-adaptation", exclude: list[str] | None = None) -> str:
    """并行提取小说工作目录中 next_batch 的全部缺失块。单独调用一次。exclude 仅列出正在执行、已完成或不再重试的块编号。"""
    # Only invalid requests reach ToolNode. Valid calls are expanded before checkpointing.
    return "未派发。请单独调用 batch_task，核对工作目录、任务模板，重新执行 workflow.py status 刷新本批。"


def load_batch(workspace, root, missing, exclude=None):
    if not isinstance(root, str) or not root.startswith("/workspace/") or ".." in PurePosixPath(root).parts:
        raise ValueError("无效工作目录")
    root = str(PurePosixPath(root))
    if not 1 <= len(missing) <= 16 or len(set(missing)) != len(missing):
        raise ValueError("无效批量")
    if exclude is not None and (not isinstance(exclude, list) or any(k not in missing for k in exclude)):
        raise ValueError("排除列表与批次不符")
    selected = [key for key in missing if key not in (exclude or [])]
    if not selected:
        raise ValueError("没有可派发的分块")
    paths = [f"{root}/workflow_state.json", *(f"{root}/tasks/{key}.json" for key in selected)]
    files = workspace.download_files(paths)
    if len(files) != len(paths) or any(f.error or not f.content for f in files):
        raise ValueError("无法读取本批模板")
    state = json.loads(files[0].content)
    if (not isinstance(state, dict) or not isinstance(state.get("next_batch"), list)
            or not isinstance(state.get("issues", {}), dict)
            or not all(isinstance(k, str) for k in state["next_batch"])
            or [k for k in state["next_batch"] if k not in state.get("issues", {})] != missing):
        raise ValueError("批次已变化")
    calls = []
    for key, file in zip(selected, files[1:]):
        description = file.content.decode().strip()
        contract = parse_task_contract(description)
        if (not contract or len(description) > 20000 or len(contract.outputs) != 1
                or contract.outputs[0].id != key or contract.outputs[0].path != key + ".json"
                or not contract.inputs or contract.inputs[0].path not in
                {f"{root}/{folder}/{key}.txt" for folder in ("chunks", "web-chunks")}):
            raise ValueError("分块与模板不匹配")
        calls.append(dict(type="tool_call", name="task", id="call_" + uuid4().hex,
                          args=dict(description=description, subagent_type="general-purpose")))
    return calls


def expand_batch(response, workspace, missing):
    for index, message in enumerate(response.result):
        if not isinstance(message, AIMessage) or len(message.tool_calls) != 1:
            continue
        call = message.tool_calls[0]
        if call["name"] != "batch_task":
            continue
        try:
            args = call["args"]
            calls = load_batch(workspace, args.get("work_dir", "/workspace/novel-adaptation"),
                               missing, args.get("exclude"))
        except ValueError:
            return
        extra = dict(message.additional_kwargs)
        extra.pop("tool_calls", None)
        updates = dict(tool_calls=calls, additional_kwargs=extra)
        if hasattr(message, "tool_call_chunks"):
            updates["tool_call_chunks"] = []
        response.result[index] = message.model_copy(update=updates)
        return
