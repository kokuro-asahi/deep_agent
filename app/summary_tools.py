"""Bound retained tool text without rewriting the graph's source messages."""

import json

from deepagents.middleware.summarization import SummarizationMiddleware
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import HumanMessage, ToolMessage

from app.active_context import RESULT_NOTICE, active_messages
from app.request_view import model_view

PREVIEW_CHARS = 2000


def _search_preview(text, room):
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        return None
    items = [item for item in data["results"][:10] if isinstance(item, dict)]
    if not items:
        return None
    lines = [f"检索 {str(data.get('query', ''))[:120]}，命中 {len(items)} 条"]
    width = max(1, room - len(lines[0]) - len(items)) // len(items)
    for item in items:
        title = str(item.get("title") or "")[:40]
        date = str(item.get("date_published") or "")[:10]
        url = str(item.get("url") or "")
        if len(url) > width // 2:
            url = str(item.get("site_name") or "链接见原文")[:30]
        lines.append(f"{title} {date} {url} {item.get('snippet', '')}"[:width])
    return "\n".join(lines)


def _preview(message, limit=PREVIEW_CHARS):
    if not isinstance(message, ToolMessage) or len(message.text) <= limit:
        return message
    text = message.text
    ref = message.id or message.tool_call_id
    notice = f"\n[工具结果共 {len(text)} {RESULT_NOTICE}{ref!r}, offset=0) 分段读取。]"
    room = limit - len(notice)
    body = _search_preview(text, room) if message.name == "bocha_search" else None
    if not body:
        tail = room // 3
        body = text[:room - tail - 3] + "\n…\n" + text[-tail:]
    content = body[:room] + notice
    if isinstance(message.content, list):
        media = [block for block in message.content if isinstance(block, dict) and block.get("type") != "text"]
        content = [{"type": "text", "text": content}, *media]
    return message.model_copy(update={"content": content})


@tool
def read_tool_result(result_id: str, runtime: ToolRuntime, offset: int = 0) -> str:
    """按缩略提示或进度记录中的 result_id 回读当前会话的工具原文。offset 为从零开始的字符位置，每页 1800 字符。"""
    for message in reversed(runtime.state["messages"]):
        if not isinstance(message, ToolMessage) or result_id not in (message.id, message.tool_call_id):
            continue
        text = message.text
        if offset < 0 or offset >= len(text):
            return "读取位置超出范围。"
        end = min(offset + 1800, len(text))
        return text[offset:end] + (f"\n[下一页 offset={end}]" if end < len(text) else "\n[原文结束]")
    return "当前会话中找不到该工具结果。"


class RetainedToolSummaryMiddleware(SummarizationMiddleware):
    # Match DeepAgents' built-in slot so the parent graph has a single summarizer.
    name = "SummarizationMiddleware"
    tools = [read_tool_result]

    @staticmethod
    def _sandbox_view(request):
        system = request.system_message
        if not system or "独立 AGS 沙箱" not in system.text:
            return request
        # The remote shell has its own copy of selected skills. DeepAgents
        # only detects mounts shared with a local shell.
        mount = "Virtual mounts without a host path mapping (not accessible from the shell):"

        def clean(text):
            if mount not in text:
                return text
            before, after = text.split(mount, 1)
            return before + mount + after.replace("\n- `/skills/`", "", 1)

        content = system.content
        if isinstance(content, str):
            content = clean(content)
        else:
            content = [clean(b) if isinstance(b, str) else
                       {**b, "text": clean(b["text"])} if isinstance(b.get("text"), str) else b
                       for b in content]
        return request.override(system_message=system.model_copy(update={"content": content}))

    def wrap_model_call(self, request, handler):
        return super().wrap_model_call(self._sandbox_view(request), lambda req: handler(model_view(req, _preview)))

    async def awrap_model_call(self, request, handler):
        return await super().awrap_model_call(self._sandbox_view(request), lambda req: handler(model_view(req, _preview)))

    def _with_progress(self, request):
        if not request.messages or not self._is_summary_message(request.messages[0]):
            return request
        history = request.state.get("messages") or request.messages
        todos = request.state.get("todos") or []
        # Rebuild from graph state on each call so corrections and newer plans win.
        # Keep user text in the human summary, never promote it to system instructions.
        goals = [m.text[:500] for m in history if isinstance(m, HumanMessage)
                 and not m.additional_kwargs.get("lc_source") and m.text.strip()]
        lines = ["历史任务记录（以最新用户要求和工具证据为准，计划状态未经独立验证）"]
        if goals:
            lines.append("初始目标：" + goals[0])
            if goals[-1] != goals[0]:
                lines.append("最近要求：" + goals[-1])
        for status, title in (("completed", "已完成"), ("in_progress", "当前进度"), ("pending", "剩余工作")):
            items = [str(t.get("content", ""))[:120] for t in todos if t.get("status") == status]
            if items:
                lines.append(title + "：" + "、".join(items[:5]) + (f"（共{len(items)}项）" if len(items) > 5 else ""))
        progress = request.state.get("task_progress")
        if progress:
            # This is a transient view, never append the snapshot to the saved summary.
            if progress.get("goal") and progress["goal"] not in goals:
                lines.append("本轮要求片段：" + progress["goal"])
            if progress.get("files"):
                lines.append("近期成果路径（未验证交付）：" + "、".join(progress["files"]))
            for field, label in (("evidence", "近期新增结果"), ("failures", "近期失败尝试")):
                records = progress.get(field)
                if records:
                    lines.append(label + "（工具、结果ID，可按需核对原文）：" +
                                 json.dumps(records, ensure_ascii=False))
            if progress.get("calls_since_progress"):
                lines.append(f"未检测到新增进展的调用次数：{progress['calls_since_progress']}")
        if len(lines) == 1:
            return request
        first = request.messages[0]
        copy = first.model_copy(update={"content": first.text + "\n\n" + "\n".join(lines)})
        return request.override(messages=[copy, *request.messages[1:]])

    def _call_with_budget(self, request, handler, **kwargs):
        view = self._with_progress(request) if kwargs.get("rejected") is not None else request
        return super()._call_with_budget(view, handler, **kwargs)

    async def _acall_with_budget(self, request, handler, **kwargs):
        view = self._with_progress(request) if kwargs.get("rejected") is not None else request
        return await super()._acall_with_budget(view, handler, **kwargs)

    def _truncate_args(self, messages, total_tokens):
        messages, changed = super()._truncate_args(messages, total_tokens)
        # A full window can be over the trigger even with no older messages
        # available for a summary. Ask the framework to recount the short view.
        if self._should_summarize(messages, total_tokens) and self._determine_cutoff_index(messages) <= 0:
            view = [_preview(m) for m in messages]
            return view, changed or any(a is not b for a, b in zip(view, messages))
        return messages, changed

    def _partition_messages(self, conversation_messages, cutoff_index):
        history, retained = super()._partition_messages(conversation_messages, cutoff_index)
        return history, [_preview(message) for message in retained]

    def _get_effective_messages(self, request):
        messages = list(super()._get_effective_messages(request))
        retained_end = 0
        event = request.state.get("_summarization_event")
        if event and messages and self._is_summary_message(messages[0]):
            # Reapply only to the retained window. New tool calls get their first
            # full reading, including explicit page reads after compression.
            retained = max(0, (event.get("created_at_index") or 0) - event["cutoff_index"])
            retained_end = 1 + retained
            messages[1:retained_end] = [_preview(m) for m in messages[1:retained_end]]
            if request.state.get("messages") or request.state.get("todos"):
                messages = self._with_progress(request.override(messages=messages)).messages
        progress = request.state.get("task_progress") or {}
        validation = progress.get("validation") or {}
        from app.agent_execution_guard import current_guard
        guard = current_guard.get()
        return active_messages(messages, _preview, retained_end, validation.get("checked"),
                               progress.get("repair"), recovering=bool(guard and guard.format_errors.recovering))
