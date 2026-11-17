import asyncio
from contextvars import ContextVar

import pytest

from app.sse import stream_events


def test_idle_parent_wait_keeps_stream_alive_until_automatic_summary(monkeypatch):
    monkeypatch.setattr("app.sse.HEARTBEAT_SECONDS", 0.01)

    async def source():
        yield "run.started", {"run_id": "parent"}
        await asyncio.sleep(0.035)
        yield "run.completed", {"message": "自动汇总完成"}

    async def run():
        items = [item async for item in stream_events(source())]
        assert items[0].startswith("event: run.started")
        assert ": keep-alive\n\n" in items
        assert "自动汇总完成" in items[-1]

    asyncio.run(run())


def test_stream_preserves_context_tokens_across_yields():
    context = ContextVar("test_sse_context", default="outside")

    async def source():
        token = context.set("inside")
        try:
            yield "first", {"value": context.get()}
            await asyncio.sleep(0)
            yield "second", {"value": context.get()}
        finally:
            context.reset(token)

    async def run():
        chunks = [chunk async for chunk in stream_events(source())]
        assert len(chunks) == 2
        assert all('"value":"inside"' in chunk for chunk in chunks)
        assert context.get() == "outside"

    asyncio.run(run())


def test_source_failure_is_forwarded_after_previous_events():
    async def source():
        yield "first", {}
        raise ValueError("stream failed")

    async def run():
        stream = stream_events(source())
        assert (await anext(stream)).startswith("event: first")
        with pytest.raises(ValueError, match="stream failed"):
            await anext(stream)

    asyncio.run(run())


def test_stream_close_cancels_pending_read_and_closes_source(monkeypatch):
    monkeypatch.setattr("app.sse.HEARTBEAT_SECONDS", 0.01)
    closed = []

    async def source():
        try:
            await asyncio.sleep(5)
            yield "unused", {}
        finally:
            closed.append(True)

    async def run():
        stream = stream_events(source())
        assert await anext(stream) == ": keep-alive\n\n"
        await stream.aclose()
        assert closed == [True]

    asyncio.run(run())
