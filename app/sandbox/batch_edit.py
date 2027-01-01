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
_LOAD = """
import ast, base64, json, os, pathlib, sys, tempfile
path, edits = json.loads(base64.b64decode(sys.stdin.read()))
p = pathlib.Path(path)
if p.resolve() != p or not p.is_file():
    sys.exit('目标文件不存在或路径包含符号链接')
limit = 10 * 1024 * 1024
if p.stat().st_size > limit:
    sys.exit('批量编辑仅支持 10 MiB 以内的文件')
original = p.read_bytes()
text = original.decode('utf-8')
"""

_TEXT_EDITS = """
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
try:
    if p.suffix.lower() == '.json':
        json.loads(text)
    elif p.suffix.lower() == '.py':
        ast.parse(text)
except (json.JSONDecodeError, SyntaxError) as exc:
    line = exc.lineno or 1
    col = getattr(exc, 'colno', None) or getattr(exc, 'offset', None) or 1
    lines = text.splitlines()
    snippet = lines[line - 1][max(0, col - 40):col + 40] if line <= len(lines) else ''
    sys.exit(f'整批未写入，第 {line} 行第 {col} 列：{exc.msg}。附近内容：{snippet}')
"""

_SCENE_SELECTION = """
selected = set(edits)
try:
    doc = json.loads(text)
except ValueError:
    sys.exit('analysis.json 格式错误，未写入')
scenes = doc.get('scenes') if isinstance(doc, dict) else None
if not isinstance(scenes, list):
    sys.exit('analysis.scenes 必须是数组')
seen = set()
for scene in scenes:
    key = scene.get('source_id') if isinstance(scene, dict) else None
    if not isinstance(key, str) or not key or key in seen:
        sys.exit('场景 source_id 缺失或重复，未写入')
    seen.add(key)
    scene['must_keep'] = key in selected
if selected - seen:
    sys.exit('未找到 source_id，未写入：' + ', '.join(sorted(selected - seen)))
text = json.dumps(doc, ensure_ascii=False, indent=2) + chr(10)
total = len(selected)
"""

_COMMIT = """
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
    return _run_edit(transport, file_path, edits, _TEXT_EDITS)


def apply_selection(transport, file_path, source_ids):
    if not file_path.endswith("/analysis.json"):
        return EditResult(error="仅允许修改 analysis.json")
    if (not isinstance(source_ids, list) or len(source_ids) > 12
            or any(not isinstance(key, str) or not key.strip() for key in source_ids)
            or len(set(source_ids)) != len(source_ids)):
        return EditResult(error="请提供最多 12 个不同的非空 source_id，未写入")
    return _run_edit(transport, file_path, source_ids, _SCENE_SELECTION)


def _run_edit(transport, file_path, edits, transform):
    payload = base64.b64encode(json.dumps([file_path, edits], ensure_ascii=False).encode()).decode()
    if len(payload) > 100_000:
        return EditResult(error="批量编辑过大，请拆成多轮提交，整批未写入")
    command = f"python3 -I -c {shlex.quote(_LOAD + transform + _COMMIT)} <<'DATA'\n{payload}\nDATA"
    result = transport.execute(command)
    if result.exit_code or not result.output.strip().isdigit():
        return EditResult(error=result.output.strip() or "批量编辑失败，请核对文件内容")
    return EditResult(path=file_path, occurrences=int(result.output.strip()))


def scene_selection_tool(backend):
    def select_novel_scenes(file_path: str, source_ids: list[str]) -> str:
        """按完整精选名单更新 analysis.json。最多 12 个 source_id，未列出的场景标为 false，所有场景均保留。"""
        result = backend.select_scenes(file_path, source_ids)
        if result.error:
            raise ToolException(result.error)
        return f"已更新 {file_path}，精选 {result.occurrences} 场，其余 must_keep=false"

    async def async_select(file_path: str, source_ids: list[str]) -> str:
        from app.agent import join_thread
        return await join_thread(select_novel_scenes, file_path, source_ids)

    return StructuredTool.from_function(
        select_novel_scenes, coroutine=async_select, handle_tool_error=True,
    )
