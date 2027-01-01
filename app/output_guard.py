"""Keep accidental context handoffs out of user-facing model updates."""

import logging
import re

from langchain.agents.middleware import AgentMiddleware, ModelResponse
from langchain_core.messages import AIMessage

from app.agent_execution_guard import current_guard, dsml_offset, retry_request
from app.model_retry import PROVIDER_ERRORS
from app.run_cancellation import check_cancelled

logger = logging.getLogger(__name__)
INTRO = "you are in the middle of a conversation that has been summarized"
HEADINGS = ("primary request and intent", "key technical concepts", "files and code sections",
            "errors and fixes", "all user messages", "pending tasks", "current work", "optional next step")
PREFIXES = ("<summary>", INTRO, "1. primary request and intent")
CORRECTION = (
    "上一条输出误用了内部上下文摘要格式。请根据用户要求和已有工具结果直接给出最终回复。"
    "禁止输出内部摘要、上下文压缩记录或调用工具。文件已发布时只说明已交付的成果和文件名。"
)


def is_handoff(text):
    body = text.lstrip().lower()
    if body.startswith(INTRO):
        return "<summary>" in body or "a condensed summary follows" in body
    if not body.startswith(("<summary>", PREFIXES[2])):
        return False
    headings = set(re.findall(r"(?m)^\s*\d+\.\s*([a-z ]+):", body))
    return len(headings.intersection(HEADINGS)) >= 2


class SummaryPrefix:
    """Delay ambiguous starts until the graph accepts a response, including retries."""

    def __init__(self):
        self.pending = ""
        self.hold = False
        self.started = False

    def feed(self, text):
        if self.hold:
            return ""
        if self.started or not text:
            return text
        text = self.pending + text
        start = text.lstrip().lower()
        self.pending = ""
        if start.startswith(PREFIXES):
            self.hold = True
            return ""
        if any(prefix.startswith(start) for prefix in PREFIXES):
            self.pending = text
            return ""
        self.started = True
        return text


def _needs_retry(response):
    return any(isinstance(m, AIMessage) and is_handoff(m.text) for m in response.result)


def _correction(request):
    check_cancelled()
    logger.warning("Rejected internal summary in main model output, retrying without tools")
    return retry_request(request, CORRECTION).override(tools=[], tool_choice=None)


def _accepted(response):
    if len(response.result) == 1:
        msg = response.result[0]
        if (isinstance(msg, AIMessage) and msg.text.strip() and not msg.tool_calls
                and not msg.invalid_tool_calls and dsml_offset(msg.text) < 0 and not is_handoff(msg.text)):
            return response
    return _fallback()


def _fallback():
    check_cancelled()
    logger.warning("Summary correction failed, using fallback")
    guard = current_guard.get()
    files = guard.progress.published if guard else []
    text = "已交付文件：" + "、".join(files) if files else "本次回复生成异常，请重试。"
    return ModelResponse(result=[AIMessage(content=text)])


class OutputGuardMiddleware(AgentMiddleware):
    def wrap_model_call(self, request, handler):
        response = handler(request)
        if _needs_retry(response):
            try:
                return _accepted(handler(_correction(request)))
            except PROVIDER_ERRORS:
                return _fallback()
        return response

    async def awrap_model_call(self, request, handler):
        response = await handler(request)
        if _needs_retry(response):
            try:
                return _accepted(await handler(_correction(request)))
            except PROVIDER_ERRORS:
                return _fallback()
        return response
