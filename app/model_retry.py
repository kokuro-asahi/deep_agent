"""Bounded retries of transient provider failures, scoped to the current model invocation."""
import asyncio
import logging
import math
import time
from contextlib import contextmanager
from contextvars import ContextVar
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

import httpx
from openai import APIConnectionError, APIError, APITimeoutError

from app.config import get_settings
from app.run_cancellation import check_cancelled, wait_or_cancel

PROVIDER_ERRORS = (APIError, httpx.TransportError)
logger = logging.getLogger(__name__)
MAX_RETRIES = 3
DEFAULT_DELAY = 2.0
MAX_DELAY = 60.0
FIRST_TOKEN_TIMEOUT = get_settings().model_first_token_timeout_seconds
STREAM_IDLE_TIMEOUT = 60.0
MODEL_CALL_TIMEOUT = 600.0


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


def retry_delay(exc, retries=0):
    fallback = min(MAX_DELAY, DEFAULT_DELAY * 2 ** retries)
    if not provider_failure(exc)[1]:
        return None
    headers = getattr(getattr(exc, "response", None), "headers", {})
    value = headers.get("retry-after")
    if not value:
        return fallback
    try:
        delay = float(value)
    except ValueError:
        try:
            delay = max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (ValueError, TypeError, OverflowError):
            return fallback
    if not math.isfinite(delay) or delay < 0:
        return fallback
    # Never retry sooner than the provider permits.
    return delay if delay <= MAX_DELAY else None


@dataclass
class Attempt:
    call_id: str | None = None
    emitted: bool = False
    previous_id: str | None = None
    wait_ms: int = 0
    retries: int = 0
    timer: asyncio.Timeout | None = None
    deadline: float = 0.0
    on_dispatch: Callable[[], Callable[[str], None] | None] | None = None
    on_monitor_start: Callable[[], None] | None = None

    def start_stream_timer(self):
        start = asyncio.get_running_loop().time()
        self.deadline = start + MODEL_CALL_TIMEOUT
        self.timer.reschedule(min(self.deadline, start + FIRST_TOKEN_TIMEOUT))

    def mark_output(self):
        self.emitted = True
        if self.timer is not None and not self.timer.expired():
            self.timer.reschedule(min(self.deadline, asyncio.get_running_loop().time() + STREAM_IDLE_TIMEOUT))


current_attempt = ContextVar("model_attempt", default=None)


def _request_marker(request: httpx.Request):
    # HTTPX runs this hook immediately before handing the request to the transport.
    attempt = current_attempt.get()
    if attempt is None or request.method != "POST":
        return
    if attempt.timer is not None:
        attempt.start_stream_timer()
    if attempt.on_monitor_start:
        attempt.on_monitor_start()
    if attempt.on_dispatch:
        return attempt.on_dispatch()


def _body_trace(mark):
    # A proxy CONNECT can precede the POST. Only the start event carries the request.
    sending_post = False

    def observe(event, info):
        nonlocal sending_post
        if event.endswith(".send_request_body.started"):
            sending_post = getattr(info.get("request"), "method", None) == b"POST"
        elif sending_post and event.endswith(".send_request_body.complete"):
            mark("request_sent_ms")

    return observe


def model_request_started(request: httpx.Request):
    if mark := _request_marker(request):
        observe = _body_trace(mark)
        previous = request.extensions.get("trace")

        def trace(event, info):
            if previous:
                previous(event, info)
            observe(event, info)

        request.extensions.update(trace=trace, model_mark=mark)


async def async_model_request_started(request: httpx.Request):
    if mark := _request_marker(request):
        observe = _body_trace(mark)
        previous = request.extensions.get("trace")

        async def trace(event, info):
            if previous:
                await previous(event, info)
            observe(event, info)

        request.extensions.update(trace=trace, model_mark=mark)


class _TimedStream(httpx.SyncByteStream):
    def __init__(self, stream, mark):
        self.stream, self.mark = stream, mark

    def __iter__(self):
        for data in self.stream:
            if data and self.mark:
                self.mark("first_body_ms")
                self.mark = None
            yield data

    def close(self):
        self.stream.close()


class _TimedAsyncStream(httpx.AsyncByteStream):
    def __init__(self, stream, mark):
        self.stream, self.mark = stream, mark

    async def __aiter__(self):
        async for data in self.stream:
            if data and self.mark:
                self.mark("first_body_ms")
                self.mark = None
            yield data

    async def aclose(self):
        await self.stream.aclose()


def model_response_started(response: httpx.Response):
    if mark := response.request.extensions.get("model_mark"):
        mark("response_headers_ms")
        if not response.is_stream_consumed:
            response.stream = _TimedStream(response.stream, mark)


async def async_model_response_started(response: httpx.Response):
    if mark := response.request.extensions.get("model_mark"):
        mark("response_headers_ms")
        if not response.is_stream_consumed:
            response.stream = _TimedAsyncStream(response.stream, mark)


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
    delay = None
    if not attempt.emitted and attempt.retries < MAX_RETRIES:
        delay = retry_delay(exc, attempt.retries)
    logger.warning("Model request failed call_id=%s error=%s status=%s emitted=%s retries=%d next_delay=%s",
                   attempt.call_id, type(exc).__name__, getattr(exc, "status_code", None),
                   attempt.emitted, attempt.retries, delay)
    if delay is None:
        raise exc
    attempt.retries += 1
    attempt.previous_id = attempt.call_id
    attempt.on_dispatch = None
    attempt.on_monitor_start = None
    attempt.wait_ms = round(delay * 1000)
    return delay


def invoke_with_retry(handler, request):
    with attempt_scope() as attempt:
        while True:
            check_cancelled()
            try:
                return handler(request)
            except PROVIDER_ERRORS as exc:
                delay = prepare_retry(attempt, exc)
            wait_or_cancel(delay)


async def _bounded_call(handler, request, attempt):
    # HTTP keepalives can prevent a socket read timeout without advancing the model.
    timer = asyncio.timeout(None)
    try:
        async with timer:
            attempt.timer = timer
            # Also bound handlers that stall before they reach the HTTP client.
            attempt.start_stream_timer()
            return await handler(request)
    except TimeoutError as exc:
        if not timer.expired():
            raise
        raise httpx.ReadTimeout("Model response deadline exceeded") from exc
    finally:
        attempt.timer = None


async def ainvoke_with_retry(handler, request, *, bound_stream=False):
    with attempt_scope() as attempt:
        while True:
            check_cancelled()
            try:
                if bound_stream:
                    return await _bounded_call(handler, request, attempt)
                return await handler(request)
            except PROVIDER_ERRORS as exc:
                delay = prepare_retry(attempt, exc)
            deadline = time.monotonic() + delay
            while (remaining := deadline - time.monotonic()) > 0:
                await asyncio.sleep(min(remaining, 0.2))
                check_cancelled()
