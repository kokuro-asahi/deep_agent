"""Shared checks for workspace edits and content-free audit fields."""

import ast
import json
from pathlib import PurePosixPath

from app.active_context import has_clipped_arguments


def validate_write(path, content):
    if has_clipped_arguments("write_file", {"content": content}):
        return "内容含历史缩略标记，请先读取原文件再修改。"
    suffix = PurePosixPath(path).suffix.lower()
    try:
        if suffix == ".json":
            json.loads(content)
        elif suffix == ".py":
            ast.parse(content)
    except (json.JSONDecodeError, SyntaxError) as exc:
        line = exc.lineno or 1
        column = getattr(exc, "colno", None) or getattr(exc, "offset", None) or 1
        lines = content.split("\n")
        snippet = lines[line - 1][max(0, column - 40):column + 40] if line <= len(lines) else ""
        return f"未写入，第 {line} 行第 {column} 列：{exc.msg}。附近内容：{snippet}"
    except (ValueError, RecursionError, OverflowError):
        return "文件语法或嵌套深度无效，未写入。"


UNCHANGED_EDIT = "新旧文本完全一致，未写入文件。请跳过此项，确需修改时先核对原文。"


def unchanged_edit(old, new):
    return isinstance(old, str) and old == new


def edit_summary(name, args):
    if not isinstance(args, dict):
        return {}
    if name == "edit_file":
        return {"old_equals_new": unchanged_edit(args.get("old_string"), args.get("new_string"))}
    if name == "batch_edit_file" and isinstance(args.get("edits"), list):
        return {"unchanged_edit_count": sum(
            unchanged_edit(item.get("old_string"), item.get("new_string"))
            for item in args["edits"] if isinstance(item, dict)
        )}
    return {}
