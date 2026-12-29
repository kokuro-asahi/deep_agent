"""One retry of a failed provider call, scoped to the current model invocation."""
import asyncio
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx
from openai import APIConnectionError, APIError, APITimeoutError

from app.run_cancellation import check_cancelled, wait_or_cancel

PROVIDER_ERRORS = (APIError, httpx.TransportError)
DEFAULT_DELAY = 2.0
MAX_DELAY = 60.0


def provider_failure(exc):
    status = getattr(exc, "status_code", None)
    detail = f"{getattr(exc, 'code', '')} {getattr(exc, 'body', '')} {exc}".lower()
    if any(term in detail for term in (
        "insufficient_quota", "insufficient_balance", "insufficient balance", "billing_hard_limit",
        "exceeded your current quota", "余额不足", "额度不足", "配额不足", "欠费",
    )):
        return "模型服务额度不足，请联系管理员。", False
    if status == 413 or any(term in detail for term in (
        "context_length_exceeded", "maximum context length", "context length exceeded",
        "context window exceeded", "上下文过长", "上下文超长", "输入过长",
    )):
        return "发送给模型的内容过大，请减少输入内容或附件后再试。", False
    if any(term in detail for term in (
        "content_filter", "content_policy", "safety_violation", "content management policy",
        "内容安全", "内容违规", "敏感内容", "安全策略",
    )):
        return "本次请求未通过内容安全检查，请调整内容后重试。", False
    if status == 401 or any(term in detail for term in ("invalid_api_key", "invalid api key", "incorrect api key")):
        return "模型服务认证失败，请联系管理员。", False
    if status == 403:
        return "模型服务拒绝访问，请联系管理员。", False
    if status == 404:
        return "模型或接口不存在，请联系管理员。", False
    if status == 408 or isinstance(exc, (APITimeoutError, httpx.TimeoutException)):
        return "模型服务响应超时，请稍后重试。", True
    if isinstance(exc, (APIConnectionError, httpx.TransportError)):
        return "无法连接模型服务，请稍后重试。", True
    if status == 429:
        return "当前请求较多，请稍后重试。", True
    if status in (400, 422):
        return "模型请求参数无效，请联系管理员。", False
    transient = status in (500, 502, 503, 504) or (status is None and any(
        term in detail for term in ("生成失败，请稍后重试", "temporarily unavailable", "try again later")
    ))
    if transient:
        return "模型服务暂时异常，请稍后重试。", True
    return "本次生成未能完成，请联系管理员。", False


def retry_delay(exc):
    if not provider_failure(exc)[1]:
        return None
    headers = getattr(getattr(exc, "response", None), "headers", {})
    value = headers.get("retry-after")
    if not value:
        return DEFAULT_DELAY
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return DEFAULT_DELAY
    if not math.isfinite(delay) or delay < 0:
        return DEFAULT_DELAY
    # Never retry sooner than the provider permits.
    return delay if delay <= MAX_DELAY else None


@dataclass
class Attempt:
    call_id: str | None = None
    emitted: bool = False
    previous_id: str | None = None
    wait_ms: int = 0


current_attempt = ContextVar("model_attempt", default=None)


@contextmanager
def attempt_scope():
    attempt = Attempt()
    token = current_attempt.set(attempt)
    try:
        yield attempt
    except httpx.TransportError as exc:
        # Distinguish streaming transport errors from unrelated HTTP tools.
        exc.model_provider_failure = True
        raise
    finally:
        current_attempt.reset(token)


def prepare_retry(attempt, exc):
    check_cancelled()
    if attempt.emitted:
        raise exc
    delay = retry_delay(exc)
    if delay is None:
        raise exc
    attempt.previous_id = attempt.call_id
    attempt.wait_ms = round(delay * 1000)
    return delay


def invoke_with_retry(handler, request):
    with attempt_scope() as attempt:
        check_cancelled()
        try:
            return handler(request)
        except PROVIDER_ERRORS as exc:
            delay = prepare_retry(attempt, exc)
        wait_or_cancel(delay)
        check_cancelled()
        return handler(request)


async def ainvoke_with_retry(handler, request):
    with attempt_scope() as attempt:
        check_cancelled()
        try:
            return await handler(request)
        except PROVIDER_ERRORS as exc:
            delay = prepare_retry(attempt, exc)
        deadline = time.monotonic() + delay
        while (remaining := deadline - time.monotonic()) > 0:
            await asyncio.sleep(min(remaining, 0.2))
            check_cancelled()
        check_cancelled()
        return await handler(request)
