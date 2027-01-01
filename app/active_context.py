"""Request-only history views. Keep one message per checkpoint entry for summary offsets."""
import json
from collections import Counter
from urllib.parse import urldefrag

from langchain_core.messages import AIMessage, ToolMessage

from app.config import Settings
from app.task_contract import HISTORY_ARGUMENT, TASK_HISTORY_PREFIX, parse_task_contract

ARG_FIELDS = {
    "write_file": ("content",), "edit_file": ("old_string", "new_string"),
    "batch_edit_file": ("edits",), "execute": ("command",),
}
RESULT_NOTICE = "字符，已缩略。仅需核对细节时用 read_tool_result(result_id="


def has_clipped_arguments(name, args):
    if name == "batch_edit_file":
        edits = args.get("edits")
        return isinstance(edits, list) and any(
            isinstance(edit, dict) and has_clipped_arguments("edit_file", edit) for edit in edits
        )
    for key in ARG_FIELDS.get(name, ()):
        value = args.get(key)
        if isinstance(value, str) and (HISTORY_ARGUMENT.search(value) or RESULT_NOTICE in value):
            return True
    return False


def search_view(message, seen, old):
    try:
        data = json.loads(message.text)
    except ValueError:
        return message
    hits = data.get("results") if isinstance(data, dict) else None
    if not hits or not isinstance(hits, list) or not all(isinstance(h, dict) for h in hits):
        return message
    items = []
    for hit in hits:
        title = "".join(str(hit.get("title") or "").casefold().split())
        snippet = " ".join(str(hit.get("snippet") or "").split())
        url = str(hit.get("url") or "")
        try:
            url = urldefrag(url).url
        except ValueError:
            pass
        keys = set()
        if url:
            keys.add(("url", url, snippet))
        if title and snippet:
            keys.add(("text", title, snippet))
        if keys & seen:
            continue
        seen.update(keys)
        items.append({**hit, "snippet": snippet[:100 if old else 240]})
    if items == hits:
        return message
    ref = message.id or message.tool_call_id
    data.update(results=items, count=len(items), omitted_duplicates=len(hits)-len(items),
                notice=f"摘要已精简，完整检索记录见 read_tool_result(result_id={ref!r})")
    return message.model_copy(update={"content": json.dumps(data, ensure_ascii=False)})


def task_history(call, result, batch_id):
    """Keep the native call/result pair but never present a partial dispatch template."""
    description = call["args"].get("description")
    if not isinstance(description, str) or description.startswith(TASK_HISTORY_PREFIX):
        return call
    try:
        contract = parse_task_contract(description)
    except ValueError:
        contract = None
    if contract is None and len(description) <= 320:
        return call
    try:
        receipt = json.loads(result.text) if result else {}
    except ValueError:
        receipt = {}
    if not isinstance(receipt, dict):
        receipt = {}
    ref = {"batch_id": batch_id, "call_id": call.get("id"), "task_id": receipt.get("task_id"),
           "status": receipt.get("status", "unknown")}
    if contract:
        ref["units"] = [item.id[:80] for item in contract.outputs[:12]]
        ref["unit_count"] = len(contract.outputs)
    text = TASK_HISTORY_PREFIX + json.dumps(ref, ensure_ascii=False)
    return {**call, "args": {**call["args"], "description": text}}


def compact_call(call, obsolete_plan, result=None, batch_id=None):
    args = call["args"]
    if call["name"] == "task":
        return task_history(call, result, batch_id)
    if obsolete_plan:
        return {**call, "args": {"todos": []}}
    if call["name"] not in ARG_FIELDS:
        return call
    # Keep the native ID for the paired receipt, without a replayable payload.
    return {**call, "args": {key: value for key, value in args.items()
                             if key not in ARG_FIELDS[call["name"]]}}


def result_limit(call, checked):
    name, args = call["name"], call["args"]
    if name in {"bocha_search", "execute"}:
        return 1000
    if name == "read_file":
        path = str(args.get("file_path", ""))
        if path.startswith("/skills/input-tv-evaluation/references/"):
            if path.endswith("/stage1-collection-spec.md") and {
                "basic_info.json", "character_map.json", "character_relations.md", "scene_dissection.md"
            } <= checked:
                return 360
        if path.startswith("/skills/"):
            return 1200
    return 2000


def active_messages(messages, preview, retained_end=0, checked=None, repair=None, recovering=False):
    # Walk backwards so newer evidence wins. A parallel batch counts as one turn.
    view = list(messages)
    checked = set(checked or ())
    repair = repair or {}
    turns = 0
    results = {}
    seen_hits = set()
    latest_plan = False
    successful = set()
    # Retain the newest unique source ranges and synthesis within a bounded working set.
    remaining = Settings.active_context_retain_chars
    retained = set()
    for i in range(len(view) - 1, -1, -1):
        msg = view[i]
        if isinstance(msg, ToolMessage):
            results[msg.tool_call_id] = i
            continue
        if not isinstance(msg, AIMessage):
            continue
        old = turns >= 2
        turns += 1
        calls = []
        batch_id = next((c.get("id") for c in msg.tool_calls if c["name"] == "task"), None) or msg.id
        for call in msg.tool_calls:
            index = results.pop(call.get("id"), None)
            if index is None:
                calls.append(call)
                continue
            result = view[index]
            name = call["name"]
            success = result.status == "success"
            obsolete = success and name == "write_todos" and latest_plan
            if success and name == "write_todos":
                latest_plan = True
            signature = (name, json.dumps(call["args"], sort_keys=True, ensure_ascii=False, default=str))
            command = str(call["args"].get("command", ""))
            replaced_check = (success and name == "execute" and signature in successful
                              and "/input-tv-evaluation/scripts/build_report.py " in command
                              and command.endswith(" --check"))
            if success:
                successful.add(signature)
            if not success and old and signature in successful:
                ref = result.id or result.tool_call_id
                result = result.model_copy(update={"content": f"后续同参数调用已成功。旧错误见 read_tool_result(result_id={ref!r})"})
            elif replaced_check:
                ref = result.id or result.tool_call_id
                result = result.model_copy(update={"content": f"已重新校验。旧记录见 read_tool_result(result_id={ref!r})"})
            elif obsolete:
                result = result.model_copy(update={"content": "历史计划已由更新的清单替代。"})
            elif success and name == "bocha_search" and isinstance(result.content, str):
                result = search_view(result, seen_hits, old)
            compact = (old or obsolete) and (success or name in ARG_FIELDS)
            if name in ARG_FIELDS and (recovering or has_clipped_arguments(name, call["args"])):
                compact = True
            calls.append(compact_call(call, obsolete, result, batch_id) if compact else call)
            if old and index >= retained_end:
                path = str(call["args"].get("file_path", ""))
                source = (name == "read_file" and (
                    path.endswith("/SKILL.md") or
                    (path.startswith(("/workspace/inputs/", "/workspace/parsed/")) and path.endswith("/document.md"))))
                repair_read = (name == "read_file" and path.startswith("/workspace/")
                               and path.rsplit("/", 1)[-1] in repair.get("files", ()))
                if not success and repair.get("result_id") in (result.id, result.tool_call_id) and repair:
                    result = preview(result, 4000)
                elif (success and (source or repair_read or name == "process_long_document") and
                        signature not in retained and len(result.text) <= remaining):
                    retained.add(signature)
                    remaining -= len(result.text)
                else:
                    result = preview(result, result_limit(call, checked))
            view[index] = result
        # Leave provider-native signed content blocks intact.
        if calls != msg.tool_calls and (isinstance(msg.content, str) or not msg.content):
            extra = dict(msg.additional_kwargs)
            extra.pop("tool_calls", None)
            updates = {"tool_calls": calls, "additional_kwargs": extra}
            if all(c["name"] in ARG_FIELDS for c in calls):
                sizes = {c["id"]: len(c["args"]["content"]) for c in msg.tool_calls
                         if isinstance(c["args"].get("content"), str)}
                updates["response_metadata"] = {**msg.response_metadata, "operation_sizes": sizes}
            if hasattr(msg, "tool_call_chunks"):
                updates["tool_call_chunks"] = []
            view[i] = msg.model_copy(update=updates)
    return view


def context_stats(batches):
    """Count visible text only. No content or hashes leave this function."""
    sizes, estimates = Counter(), Counter()
    seen, duplicate = set(), 0

    def count(category, text):
        nonlocal duplicate
        if not text:
            return
        sizes[category] += len(text)
        # Rough language-aware estimate, distinct from provider-reported usage.
        ascii_len = len(text.encode("ascii", "ignore"))
        estimates[category] += len(text) - ascii_len + (ascii_len + 3) // 4
        if text in seen:
            duplicate += len(text)
        seen.add(text)

    for batch in batches:
        skills = set()
        for msg in batch:
            category = getattr(msg, "type", "other")
            if getattr(msg, "additional_kwargs", {}).get("lc_source") == "summarization":
                category = "summary"
            elif isinstance(msg, ToolMessage) and msg.tool_call_id in skills:
                category = "skill"
            count(category, getattr(msg, "text", ""))
            for call in getattr(msg, "tool_calls", ()):
                if call["name"] == "read_file" and str(call["args"].get("file_path", "")).startswith("/skills/"):
                    skills.add(call.get("id"))
                count("tool_args", json.dumps(call["args"], ensure_ascii=False, default=str))
    return {"chars": dict(sizes), "estimated_tokens": dict(estimates),
            "duplicate_char_ratio": round(duplicate / max(1, sum(sizes.values())), 4)}
