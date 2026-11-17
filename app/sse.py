import json
import asyncio
from collections.abc import AsyncIterator
from typing import Any


HEARTBEAT_SECONDS = 15


def encode_sse(event: str, data: dict[str, Any]) -> str:
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n"


async def stream_events(events: AsyncIterator[tuple[str, dict[str, Any]]]) -> AsyncIterator[str]:
    queue = asyncio.Queue(maxsize=1)
    done = object()

    async def produce():
        try:
            # A single producer owns every generator resume and close. RunService
            # holds ContextVar tokens across yields; resuming it in a new task
            # per event would reset those tokens in a different Context.
            async for event, data in events:
                await queue.put(encode_sse(event, data))
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await queue.put(exc)
        else:
            await queue.put(done)
        finally:
            close = getattr(events, "aclose", None)
            if close is not None:
                await close()

    producer = asyncio.create_task(produce())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT_SECONDS)
            except TimeoutError:
                yield ": keep-alive\n\n"
                continue
            if item is done:
                break
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        producer.cancel()
        await asyncio.gather(producer, return_exceptions=True)
