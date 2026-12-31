"""Coalesce a model turn's same-file edits before LangGraph dispatches tools."""

import base64
import json
import shlex
from collections import defaultdict

from deepagents.backends.protocol import EditResult
from deepagents.backends.utils import validate_path
from langchain_core.messages import AIMessage
from langchain_core.tools import StructuredTool, ToolException

from app.sandbox.edit_validation import UNCHANGED_EDIT, unchanged_edit


def merge_edits(response):
    for index, message in enumerate(response.result):
        if not isinstance(message, AIMessage) or len(message.tool_calls) < 2:
            continue
        groups = defaultdict(list)
        for pos, call in enumerate(message.tool_calls):
            if call["name"] not in {"write_file", "edit_file", "delete"}:
                continue
            path = call["args"].get("file_path")
            if isinstance(path, str):
                try:
                    path = validate_path(path)
                except ValueError:
                    continue
                if path.startswith("/workspace/"):
                    groups[path].append(pos)

        calls = list(message.tool_calls)
        for path, positions in groups.items():
            if len(positions) < 2 or any(calls[i]["name"] != "edit_file" for i in positions):
                continue
            first, *others = positions
            edits = [{k: v for k, v in calls[i]["args"].items() if k != "file_path"} for i in positions]
            calls[first] = {**calls[first], "name": "batch_edit_file",
                            "args": {"file_path": path, "edits": edits}}
            for i in others:
                calls[i] = None

        if None in calls:
            # The graph, checkpoint and next model request must agree on the surviving IDs.
            extra = dict(message.additional_kwargs)
            extra.pop("tool_calls", None)
            updates = {"tool_calls": [c for c in calls if c], "additional_kwargs": extra}
            if hasattr(message, "tool_call_chunks"):
                updates["tool_call_chunks"] = []
            response.result[index] = message.model_copy(update=updates)
    return response


def batch_tool(backend):
    def batch_edit_file(file_path: str, edits: list[dict]) -> str:
        """Apply an ordered set of exact text edits to one workspace file."""
        result = backend.batch_edit(file_path, edits)
        if result.error:
            raise ToolException(result.error)
        return f"已合并执行 {len(edits)} 项编辑，共替换 {result.occurrences} 处，文件 {file_path}"

    async def async_batch_edit(file_path: str, edits: list[dict]) -> str:
        from app.agent import join_thread
        return await join_thread(batch_edit_file, file_path, edits)

    return StructuredTool.from_function(
        batch_edit_file, coroutine=async_batch_edit, handle_tool_error=True,
    )


# Executed inside the sandbox while the session's path write lock is held.
# User data travels on stdin, never interpolated into the program.
_PROGRAM = """
import base64, json, os, pathlib, sys, tempfile
path, edits = json.loads(base64.b64decode(sys.stdin.read()))
p = pathlib.Path(path)
if p.resolve() != p or not p.is_file():
    sys.exit('目标文件不存在或路径包含符号链接')
limit = 10 * 1024 * 1024
if p.stat().st_size > limit:
    sys.exit('批量编辑仅支持 10 MiB 以内的文件')
original = p.read_bytes()
text = original.decode('utf-8')
total = 0
for i, edit in enumerate(edits, 1):
    old, new = edit['old_string'], edit['new_string']
    count = text.count(old)
    if not count or (count > 1 and not edit.get('replace_all')):
        sys.exit(f'第 {i} 项匹配 {count} 处，整批未写入。请重新读取文件并提供唯一匹配文本。')
    if len(text) + count * (len(new) - len(old)) > limit:
        sys.exit('编辑结果超过大小限制')
    text = text.replace(old, new)
    total += count
data = text.encode('utf-8')
if len(data) > limit:
    sys.exit('编辑结果超过大小限制')
tmp = tempfile.NamedTemporaryFile(dir=p.parent, delete=False)
staged = pathlib.Path(tmp.name)
try:
    with tmp:
        tmp.write(data)
    if p.resolve() != p or p.read_bytes() != original:
        sys.exit('编辑期间文件已变化，整批未写入，请重新读取')
    os.replace(staged, p)
finally:
    staged.unlink(missing_ok=True)
print(total)
"""


def apply_edits(transport, file_path, edits):
    for index, item in enumerate(edits, 1):
        if (set(item) - {"old_string", "new_string", "replace_all"}
                or not isinstance(item.get("old_string"), str) or not item["old_string"]
                or not isinstance(item.get("new_string"), str)
                or not isinstance(item.get("replace_all", False), bool)):
            return EditResult(error=f"第 {index} 项编辑参数无效，整批未写入")
        if unchanged_edit(item["old_string"], item["new_string"]):
            return EditResult(error=f"第 {index} 项{UNCHANGED_EDIT}整批未写入，请移除此项后再提交其余编辑。")
    payload = base64.b64encode(json.dumps([file_path, edits], ensure_ascii=False).encode()).decode()
    if len(payload) > 100_000:
        return EditResult(error="批量编辑过大，请拆成多轮提交，整批未写入")
    command = f"python3 -I -c {shlex.quote(_PROGRAM)} <<'DATA'\n{payload}\nDATA"
    result = transport.execute(command)
    if result.exit_code or not result.output.strip().isdigit():
        return EditResult(error=result.output.strip() or "批量编辑失败，请核对文件内容")
    return EditResult(path=file_path, occurrences=int(result.output.strip()))
