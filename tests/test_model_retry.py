import asyncio
import json

import httpx
import pytest
from langchain.agents.middleware import ModelResponse
from langchain_openai import ChatOpenAI
from openai import APIError, APIStatusError
from pydantic import SecretStr

from app.agent_execution_guard import ExecutionMiddleware
from app.credential_redaction import model_credentials
from app.errors import classify_run_error
from app.model_retry import retry_delay
from app.run_cancellation import cancellation_scope
from app.run_timing import GraphTimings


@pytest.mark.parametrize("retry", [False, True])
def test_model_http_timing_starts_at_dispatch_and_updates_same_event(monkeypatch, retry):
    from datetime import datetime, timezone

    from app.business_store import business_store
    from app.config import Settings
    from app.model_retry import current_attempt
    from app.observability import run_context
    from app.runtime import AgentRuntime

    starts, finishes = [], []

    def start(*args):
        starts.append(args)
        return len(starts)

    monkeypatch.setattr("app.model_retry.DEFAULT_DELAY", 0)
    monkeypatch.setattr(business_store, "start_model_call", start)
    monkeypatch.setattr(business_store, "finish_model_call", lambda *args: finishes.append(args))
    monkeypatch.setattr("app.models.model_connection", lambda *args: {
        "model": "m", "base_url": "https://gateway.invalid/v1", "api_key": "test",
    })
    timings = GraphTimings(task_id="child")
    model = AgentRuntime(Settings()).create_model()

    async def respond(client, request):
        number = current_attempt.get().retries + 1
        async with asyncio.timeout(2):
            while len(starts) < number:
                await asyncio.sleep(0.005)
        assert len(finishes) < number
        if retry and number == 1:
            raise httpx.ReadTimeout("model timed out", request=request)
        return httpx.Response(200, request=request, json={
            "id": "test", "model": "m", "object": "chat.completion", "created": 1,
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"},
                         "finish_reason": "stop"}],
        })

    monkeypatch.setattr(httpx.AsyncClient, "_send_single_request", respond)

    async def handle(request):
        attempt = current_attempt.get()
        before = attempt.timer.when()
        await asyncio.sleep(0.02)
        ready = datetime.now(timezone.utc)
        await model.ainvoke("hello", {"callbacks": [timings]})
        assert attempt.timer.when() > before
        assert starts[-1][4] >= ready
        return ModelResponse(result=[])

    async def run():
        with run_context(run_id="run-test", user_id="user", thread_id="thread"):
            await ExecutionMiddleware(bound_stream=True).awrap_model_call(None, handle)
            await timings.save("completed")

    asyncio.run(run())
    assert len(starts) == len(finishes) == (2 if retry else 1)
    finishes.sort()
    if retry:
        assert finishes[0][:2] == (1, "failed")
        assert starts[1][5]["retry_of"] == starts[0][5]["model_call_id"]
    _, run_id, user, thread, timestamp, details = starts[-1]
    assert (run_id, user, thread) == ("run-test", "user", "thread")
    assert details["task_id"] == "child" and details["started_at"] == timestamp.isoformat()
    event_id, status, elapsed, updated, output = finishes[-1]
    assert (event_id, status) == (len(starts), "completed")
    assert output["retry_count"] == int(retry)
    assert updated == {**details, "ended_at": updated["ended_at"]}
    assert elapsed >= 0 and not timings.rows


def failure(message="生成失败，请稍后重试", status=None, headers=None):
    request = httpx.Request("POST", "https://gateway.invalid")
    if status:
        response = httpx.Response(status, request=request, headers=headers)
        return APIStatusError(message, response=response, body=None)
    return APIError(message, request, body=None)


@pytest.mark.parametrize("status,message", [
    (429, "insufficient_quota"), (500, "context_length_exceeded"),
    (503, "content_filter"), (401, "bad key"), (403, "forbidden"),
    (None, "unknown"), (None, "余额不足，请稍后重试"),
])
def test_permanent_failure(status, message):
    error = failure(message, status)
    assert retry_delay(error) is None
    assert not classify_run_error(error)["retryable"]


def test_delay():
    assert retry_delay(failure()) == 2
    assert retry_delay(failure(status=429, headers={"Retry-After": "9"})) == 9
    assert retry_delay(failure(status=429, headers={"Retry-After": "90"})) is None
    assert retry_delay(failure(status=503, headers={"Retry-After": "invalid"})) == 2


@pytest.mark.parametrize("partial", [False, True])
@pytest.mark.parametrize("use_async", [False, True])
def test_stream_failure(monkeypatch, partial, use_async):
    monkeypatch.setattr("app.model_retry.DEFAULT_DELAY", 0)
    timings = GraphTimings(task_id="child" if use_async else None)
    config = {"callbacks": [timings]}
    requests = []

    def respond(request):
        requests.append(request.content)
        delta = {"role": "assistant", "content": "ok"}
        frame = {"id": "test", "object": "chat.completion.chunk", "created": 1, "model": "m",
                 "choices": [{"index": 0, "delta": delta, "finish_reason": None}]}
        data = "data: " + json.dumps(frame) + "\n\n"
        if len(requests) == 1:
            data = (data if partial else "") + 'data: {"error":{"message":"生成失败，请稍后重试"}}\n\n'
        return httpx.Response(200, text=data + "data: [DONE]\n\n", headers={"content-type": "text/event-stream"})

    middleware = ExecutionMiddleware()
    received = []

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            model = ChatOpenAI(model="m", api_key="test", max_retries=0, http_async_client=client)

            async def handle(request):
                async for chunk in model.astream("hello", config):
                    received.append(chunk.content)
                return ModelResponse(result=[])
            await middleware.awrap_model_call(None, handle)

    def invoke():
        if use_async:
            return asyncio.run(run())
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            model = ChatOpenAI(model="m", api_key="test", max_retries=0, http_client=client)

            def handle(request):
                for chunk in model.stream("hello", config):
                    received.append(chunk.content)
                return ModelResponse(result=[])
            middleware.wrap_model_call(None, handle)

    if partial:
        with pytest.raises(APIError):
            invoke()
        assert len(requests) == 1
    else:
        invoke()
        assert len(requests) == 2 and requests[0] == requests[1]
        assert timings.rows[-1][4]["retry_of"] == timings.rows[0][4]["model_call_id"]
        assert timings.rows[-1][5]["retry_count"] == 1
        assert timings.rows[-1][2] == "completed"
    assert "".join(received) == "ok"
    assert "生成失败" in timings.rows[0][5]["upstream_error"]


def test_retry_limit_and_redaction(monkeypatch):
    monkeypatch.setattr("app.model_retry.DEFAULT_DELAY", 0)
    timings = GraphTimings()
    calls = []

    def handle(request):
        calls.append(request)
        error = failure("生成失败，请稍后重试 private-key")
        timings.on_chat_model_start({}, [], run_id=len(calls))
        timings.on_llm_error(error, run_id=len(calls))
        raise error

    with model_credentials(SecretStr("private-key")), pytest.raises(APIError):
        ExecutionMiddleware().wrap_model_call(None, handle)
    assert len(calls) == 4
    assert timings.rows[-1][5]["retry_count"] == 3
    assert "private-key" not in str(timings.rows)
    assert timings.rows[-1][2] == "failed"


def test_cancel_before_retry():
    with cancellation_scope() as signal:
        def handle(request):
            signal.set()
            raise failure()
        with pytest.raises(asyncio.CancelledError):
            ExecutionMiddleware().wrap_model_call(None, handle)


def test_tool_argument_chunk_blocks_retry():
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    timings = GraphTimings()
    calls = []

    def handle(request):
        calls.append(request)
        timings.on_chat_model_start({}, [], run_id="tool")
        chunk = ChatGenerationChunk(message=AIMessageChunk(
            content="", tool_call_chunks=[{"name": "execute", "args": "{", "index": 0, "id": "call"}]))
        timings.on_llm_new_token("", run_id="tool", chunk=chunk)
        raise failure()

    with pytest.raises(APIError):
        ExecutionMiddleware().wrap_model_call(None, handle)
    assert len(calls) == 1


def test_cancel_during_retry_wait():
    async def run():
        with cancellation_scope() as signal:
            calls = []

            async def handle(request):
                calls.append(request)
                asyncio.get_running_loop().call_soon(signal.set)
                raise failure(status=429, headers={"Retry-After": "30"})

            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(ExecutionMiddleware().awrap_model_call(None, handle), 1)
            assert len(calls) == 1

    asyncio.run(run())


def test_graph_retries_only_second_model_call(monkeypatch):
    from deepagents import create_deep_agent
    from langchain_core.messages import AIMessage
    from langgraph.checkpoint.memory import InMemorySaver
    from app.runtime import AgentRuntime
    from test_subagents import ToolModel, settings

    monkeypatch.setattr("app.model_retry.DEFAULT_DELAY", 0)
    executed = []
    attempts = []

    def lookup(value: str):
        """Look up a value."""
        executed.append(value)
        return value

    class FlakyModel(ToolModel):
        def _generate(self, messages, *args, **kwargs):
            attempts.append(messages[-1].content)
            if len(attempts) == 2:
                raise failure()
            return super()._generate(messages, *args, **kwargs)

    model = FlakyModel(responses=[
        AIMessage(content="", tool_calls=[dict(name="lookup", args={"value": "saved"}, id="call")]),
        AIMessage(content="完成"),
    ])
    runtime = AgentRuntime(settings())
    runtime.checkpointer = InMemorySaver()
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [lookup])
    graph = create_deep_agent(**runtime.deep_agent_kwargs())
    timings = GraphTimings()
    result = graph.invoke({"messages": [("user", "查一下")]},
                          {"callbacks": [timings], "configurable": {"thread_id": "retry"}})
    assert result["messages"][-1].content == "完成"
    assert executed == ["saved"]
    assert attempts[1:] == ["saved", "saved"]
    assert [row[2] for row in timings.rows if row[1] == "model.call"] == ["completed", "failed", "completed"]


def test_gateway_backoff(monkeypatch, caplog):
    waits = []
    monkeypatch.setattr("app.model_retry.wait_or_cancel", waits.append)

    def handle(request):
        if len(waits) < 3:
            raise failure("private-response", status=502)
        return ModelResponse(result=[])

    ExecutionMiddleware().wrap_model_call(None, handle)
    assert waits == [2, 4, 8]
    assert "status=502" in caplog.text
    assert "private-response" not in caplog.text


def test_novel_stalled_first_token_retries_same_request(monkeypatch):
    monkeypatch.setattr("app.model_retry.FIRST_TOKEN_TIMEOUT", 0.03)
    monkeypatch.setattr("app.model_retry.DEFAULT_DELAY", 0)
    calls = []
    timings = GraphTimings(task_id="child")

    async def handle(request):
        calls.append(request)
        if len(calls) == 1:
            # Empty streaming frames should not reset the deadline.
            while True:
                timings.on_llm_new_token("", run_id="empty")
                await asyncio.sleep(0.005)
        return ModelResponse(result=[])

    async def run():
        await asyncio.wait_for(ExecutionMiddleware(bound_stream=True).awrap_model_call(None, handle), 1)

    asyncio.run(run())
    assert calls == [None, None]


@pytest.mark.parametrize("continuous", [False, True])
def test_novel_partial_stream_timeout_never_replays(monkeypatch, continuous):
    monkeypatch.setattr("app.model_retry.STREAM_IDLE_TIMEOUT", 0.03)
    monkeypatch.setattr("app.model_retry.MODEL_CALL_TIMEOUT", 0.12)
    calls = []
    timings = GraphTimings(task_id="child")

    async def handle(request):
        calls.append(request)
        while True:
            timings.on_llm_new_token("x", run_id="partial")
            await asyncio.sleep(0.005 if continuous else 2)

    async def run():
        with pytest.raises(httpx.ReadTimeout):
            await asyncio.wait_for(ExecutionMiddleware(bound_stream=True).awrap_model_call(None, handle), 1)

    asyncio.run(run())
    assert len(calls) == 1


@pytest.mark.parametrize("asynchronous", [False, True])
def test_transport_timing_precedes_visible_output(monkeypatch, asynchronous):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread
    from app.config import Settings
    from app.model_retry import attempt_scope
    from app.runtime import AgentRuntime

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta in ({"reasoning_content": "hidden"}, {"content": "ok"}):
                payload = {"id": "test", "model": "m", "object": "chat.completion.chunk",
                           "created": 1, "choices": [{"index": 0, "delta": delta}]}
                self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")

    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        monkeypatch.setattr("app.models.model_connection", lambda *args: {
            "model": "m", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "api_key": "test",
        })
        model = AgentRuntime(Settings()).create_model()
        timings = GraphTimings(task_id="child")
        config = {"callbacks": [timings]}
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()

        async def consume():
            return "".join([part.content async for part in model.astream("hello", config)])

        try:
            with attempt_scope():
                text = asyncio.run(consume()) if asynchronous else "".join(
                    part.content for part in model.stream("hello", config))
        finally:
            server.shutdown()
            thread.join()
    assert text == "ok"
    output = timings.rows[0][-1]
    assert output["before_http_ms"] >= 0
    assert 0 <= output["request_sent_ms"] <= output["response_headers_ms"] <= output["first_body_ms"]
    assert output["first_body_ms"] <= output["first_chunk_ms"]
    assert "hidden" not in str(output)


def test_model_timing_only_retains_tool_identifiers():
    from types import SimpleNamespace

    timing = GraphTimings()
    timing.on_chat_model_start({}, [], run_id="m")
    message = SimpleNamespace(content="private reply", tool_calls=[
        {"id": "a", "args": {"command": "private command"}}, {"id": "b"}
    ])
    response = SimpleNamespace(generations=[[SimpleNamespace(message=message)]])
    timing.on_llm_end(response, run_id="m")
    assert timing.rows[0][5]["tool_call_ids"] == ["a", "b"]
    assert "private" not in str(timing.rows)
