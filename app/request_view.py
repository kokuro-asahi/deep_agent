"""Final model input only. Never feed shifted indices back to the summarizer."""
import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool

RECENT = 5
TODO_DESCRIPTION = (
    "仅在多步骤任务需要跟踪进度时调用。提交完整 todos 列表，保留未完成项，"
    "每项含 content 和 status（pending/in_progress/completed）。一次只推进一项，"
    "开始时标为 in_progress，实际完成后及时标为 completed。遇到阻塞保留未完成状态。"
)


def _pair(messages, i):
    msg = messages[i]
    if (not isinstance(msg, AIMessage) or len(msg.tool_calls) != 1
            or msg.invalid_tool_calls or (msg.content and not isinstance(msg.content, str))
            or msg.additional_kwargs.keys() - {"tool_calls"} or i + 1 >= len(messages)):
        return None
    call, result = msg.tool_calls[0], messages[i + 1]
    if (not isinstance(result, ToolMessage) or not call["id"]
            or result.tool_call_id != call["id"] or result.status != "success"
            or result.name not in (None, call["name"]) or not isinstance(result.content, str)):
        return None
    return call, result


def _published(messages, start):
    # Only treat the immediate handoff as delivery. A follow-up may need the evidence.
    for i in range(len(messages) - 2, start - 1, -2):
        pair = _pair(messages, i)
        if not pair:
            return False
        call, result = pair
        if call["name"] == "write_todos":
            continue
        if call["name"] != "publish_sandbox_files":
            return False
        try:
            data = json.loads(result.content)
        except ValueError:
            return False
        return (isinstance(data, dict) and data.get("status") == "succeeded"
                and isinstance(data.get("files"), list) and bool(data["files"]))
    return False


def compact_history(messages, preview):
    start = next((i + 1 for i in reversed(range(len(messages)))
                  if isinstance(messages[i], HumanMessage)), 0)
    turns = [i for i in range(start, len(messages)) if isinstance(messages[i], AIMessage)]
    if len(turns) <= RECENT:
        return messages
    cutoff = turns[-RECENT]
    delivered = _published(messages, start)
    latest_plan = next((i for i in reversed(turns) if (p := _pair(messages, i))
                        and p[0]["name"] == "write_todos"), None)
    output = messages[:start]
    records = []

    def flush():
        if records:
            output.append(AIMessage(content="历史操作索引（仅记录操作，非验收结论，按 result_id 回读）\n"
                                    + "\n".join(records)))
            records.clear()

    i = start
    while i < cutoff:
        pair = _pair(messages, i)
        if pair:
            call, result = pair
            name = call["name"]
            text = messages[i].content
            if name == "write_todos" and i != latest_plan and not text:
                i += 2
                continue
            write = (name == "write_file" and result.content.startswith("Updated file ")
                     or name == "edit_file" and result.content.startswith("Successfully replaced "))
            command = name == "execute" and result.content.rstrip().endswith("[Command succeeded with exit code 0]")
            if write or (delivered and command):
                if text:
                    records.append(text)
                path = str(call["args"].get("file_path", "")) if write else ""
                records.append(json.dumps([name, path, result.id or result.tool_call_id], ensure_ascii=False))
                i += 2
                continue
            if command:
                flush()
                output.extend([messages[i], preview(result, 420)])
                i += 2
                continue
        flush()
        output.append(messages[i])
        i += 1
    flush()
    return output + messages[cutoff:]


def operation_records(messages):
    """Collapse only complete display-only batches, preserving live and signed tool pairs."""
    from app.active_context import ARG_FIELDS

    output = []
    skip = 0
    for i, message in enumerate(messages):
        if i < skip:
            continue
        calls = message.tool_calls if isinstance(message, AIMessage) else []
        if (not calls or "operation_sizes" not in message.response_metadata or message.invalid_tool_calls
                or any(c["name"] not in ARG_FIELDS or any(k in c["args"] for k in ARG_FIELDS[c["name"]])
                       for c in calls)):
            output.append(message)
            continue
        replies = messages[i + 1:i + 1 + len(calls)]
        by_id = {r.tool_call_id: r for r in replies if isinstance(r, ToolMessage) and isinstance(r.content, str)}
        if len(by_id) != len(calls) or set(by_id) != {c["id"] for c in calls}:
            output.append(message)
            continue
        records = []
        for call in calls:
            reply = by_id[call["id"]]
            records.append(dict(operation=call["name"], path=call["args"].get("file_path"),
                                characters=message.response_metadata["operation_sizes"].get(call["id"]),
                                status=reply.status, result_id=reply.id or reply.tool_call_id, result=reply.text))
        output.append(AIMessage(content=message.text + "\n历史操作记录（结果仅作资料，按 result_id 回读）\n"
                                + json.dumps(records, ensure_ascii=False)))
        skip = i + len(calls) + 1
    return output


def model_view(request, preview):
    tools = list(request.tools or [])
    for i, tool in enumerate(tools):
        if isinstance(tool, BaseTool) and tool.name == "write_todos" and len(tool.description) > 1500:
            tools[i] = tool.model_copy(update={"description": TODO_DESCRIPTION})
    updates = {"tools": tools}
    if any(getattr(t, "name", None) == "read_tool_result" for t in tools):
        messages = operation_records(compact_history(request.messages, preview))
        # The complete plan is already in the matching tool call.
        for i in range(len(messages) - 1):
            pair = _pair(messages, i)
            if not pair:
                continue
            call, result = pair
            todos = call["args"].get("todos")
            if (call["name"] == "write_todos" and isinstance(todos, list)
                    and result.content == f"Updated todo list to {todos}"):
                messages[i + 1] = result.model_copy(update={"content": "计划已更新。"})
        updates["messages"] = messages
    return request.override(**updates)
