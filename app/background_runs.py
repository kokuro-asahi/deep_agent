"""Own execution independently of any HTTP response or SSE subscriber."""

import asyncio
import logging
from contextlib import aclosing
from time import monotonic

from app.errors import classify_run_error
from app.run_events import run_event_store
from app.sse import encode_sse
from app.credential_redaction import redact_credentials


logger = logging.getLogger(__name__)
TERMINAL_EVENTS = {"run.completed", "run.failed"}
POLL_SECONDS = 0.5


class BackgroundRuns:
    def __init__(self, store=None):
        self.store = store or run_event_store
        self.tasks = {}

    async def submit(self, service, request):
        try:
            await service.prepare_run(request)
            await service.initialize_stream(request)
        except BaseException:
            await service.finish_run()
            raise
        guard = service._run_guard
        task = asyncio.create_task(self._execute(service, request), name=f"background-{guard.run_id}")
        self.tasks[guard.run_id] = task
        def finished(completed):
            self.tasks.pop(guard.run_id, None)
            if not completed.cancelled() and completed.exception() is not None:
                error = completed.exception()
                logger.error("Background run cleanup failed: %s: %s", guard.run_id,
                             redact_credentials(str(error)))
        task.add_done_callback(finished)
        return {"run_id": guard.run_id, "user_id": request.user_id,
                "thread_id": guard.thread_id, "status": "running"}

    async def _execute(self, service, request):
        run_id = service._run_guard.run_id
        queue = asyncio.Queue(maxsize=256)
        done = object()
        sequence = 0
        pending = []
        terminal = False
        last_flush = monotonic()

        async def produce():
            try:
                # One task owns all generator resumes and ContextVar tokens.
                async with aclosing(service.run_stream(request)) as events:
                    async for event in events:
                        await queue.put(event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                await queue.put(exc)
            else:
                await queue.put(done)

        async def flush():
            nonlocal sequence, terminal, last_flush
            if pending:
                batch = [(sequence + index, event, data) for index, (event, data) in enumerate(pending, 1)]
                await asyncio.to_thread(self.store.append, run_id, batch)
                sequence = batch[-1][0]
                terminal = terminal or any(event in TERMINAL_EVENTS for _, event, _ in batch)
                pending.clear()
                last_flush = monotonic()

        producer = asyncio.create_task(produce())
        try:
            while True:
                try:
                    async with asyncio.timeout(0.1):
                        item = await queue.get()
                except TimeoutError:
                    await flush()
                    continue
                if item is done:
                    await flush()
                    break
                if isinstance(item, Exception):
                    raise item
                event, data = item
                # Coalesce token chunks before persisting, without delaying
                # tool/plan/terminal events or letting subscribers block work.
                if event == "message.delta" and pending and pending[-1][0] == event:
                    pending[-1] = (event, {**data, "text": pending[-1][1]["text"] + data["text"]})
                else:
                    pending.append((event, data))
                if (event != "message.delta" or len(pending[-1][1].get("text", "")) >= 1024
                        or monotonic() - last_flush >= 0.1):
                    await flush()
        except BaseException as exc:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            if isinstance(exc, asyncio.CancelledError):
                error = {"code": "AGENT_RUN_FAILED", "message": "服务停止，任务执行已中断", "retryable": False}
            else:
                logger.error("Background run failed: %s: %s", run_id, redact_credentials(str(exc)))
                error = classify_run_error(exc)
            try:
                if not terminal:
                    from app.business_store import business_store
                    await asyncio.to_thread(business_store.fail_run, run_id, error["code"], error["message"], error["retryable"])
                    pending.append(("run.failed", {"run_id": run_id, "thread_id": service._run_guard.thread_id,
                                                   "status": "failed", "error": error}))
                    await flush()
            except Exception as persist_error:
                logger.error("Could not persist background run failure: %s: %s", run_id,
                             redact_credentials(str(persist_error)))
        finally:
            producer.cancel()
            await asyncio.gather(producer, return_exceptions=True)
            await service.finish_run()

    async def stop(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()


async def subscribe_run(user_id, run_id, after=0, store=None):
    """Replay committed events; closing this generator only ends observation."""
    store = store or run_event_store
    last_output = monotonic()
    while True:
        rows = await asyncio.to_thread(store.read, user_id, run_id, after)
        for row in rows:
            after = row["sequence"]
            yield f"id: {after}\n" + encode_sse(row["event"], row["data"])
            last_output = monotonic()
            if row["event"] in TERMINAL_EVENTS:
                return
        if rows:
            continue
        run = await asyncio.to_thread(store.get_run, user_id, run_id)
        if run is None:
            return
        if run["status"] in {"completed", "failed"}:
            # A completion can commit between the read above and status read.
            # Drain its final events before using the durable result fallback.
            if await asyncio.to_thread(store.read, user_id, run_id, after, 1):
                continue
            # The runner may still be persisting its terminal batch. A final
            # snapshot is authoritative, including after a server restart.
            yield encode_sse("run.snapshot", {key: run.get(key) for key in
                            ("run_id", "user_id", "thread_id", "status", "message", "usage", "error")})
            return
        if monotonic() - last_output >= 15:
            yield ": keep-alive\n\n"
            last_output = monotonic()
        await asyncio.sleep(POLL_SECONDS)


background_runs = BackgroundRuns()
