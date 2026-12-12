import asyncio

import pytest
from fastapi import HTTPException

from app.api.runs import create_run
from app.schemas import CurrentUser, RunCreateRequest
from app.services import RunService, business_store


@pytest.fixture
def admission(monkeypatch):
    active = {}

    class Guard:
        def __init__(self, business, user, thread):
            self.user_id, self.thread_id = user, thread
            self.run_id = f"run-{user}-{thread}"
            self.thread = None
            self.used_sandbox = False
            self.closed = False

        def open(self):
            key = (self.user_id, self.thread_id)
            if key in active:
                raise HTTPException(409, detail={"error": {"code": "SESSION_BUSY"}})
            active[key] = self

        async def start_heartbeat(self, manager):
            pass

        def close(self, clean=True):
            if active.get((self.user_id, self.thread_id)) is self:
                active.pop((self.user_id, self.thread_id))
            self.closed = True

        async def finish(self, manager):
            self.close()

    monkeypatch.setattr("app.run_guard.RunGuard", Guard)
    monkeypatch.setattr("app.services.runtime.get_sandbox_manager", lambda: None)
    monkeypatch.setattr(business_store, "get_or_create_thread", lambda user, thread, *args:
                        {"thread_id": thread or "new", "context_version": 1})
    monkeypatch.setattr(business_store, "get_thread", lambda *args: {"thread_id": "chat"})
    monkeypatch.setattr("app.run_events.run_event_store.get_run", lambda *args: {"status": "running"})
    return active


def body(stream=True):
    return RunCreateRequest(thread_id="chat", stream=stream, content=[{"type": "text", "text": "hello"}])


def test_background_submission_keeps_admission_until_execution_ends(admission, monkeypatch):
    from app.background_runs import background_runs
    from app.run_events import run_event_store

    released = asyncio.Event()
    events = []

    async def initialize(self, request):
        pass

    async def stream(self, request):
        try:
            yield "run.started", {"run_id": self._run_guard.run_id}
            await released.wait()
            yield "run.completed", {"run_id": self._run_guard.run_id}
        finally:
            await self.finish_run()

    monkeypatch.setattr(RunService, "initialize_stream", initialize)
    monkeypatch.setattr(RunService, "run_stream", stream)
    monkeypatch.setattr(run_event_store, "append", lambda run_id, batch: events.extend(batch))
    user = CurrentUser(user_id="alice", username="alice", access_level=1, is_admin=False)

    async def run():
        first = await create_run(body(), user)
        task = background_runs.tasks[first.run_id]
        assert admission
        with pytest.raises(HTTPException) as exc:
            await create_run(body(), user)
        assert exc.value.status_code == 409
        assert not task.done()  # Returning the POST response leaves execution alive.
        released.set()
        await task
        assert not admission
        assert events[-1][1] == "run.completed"

    asyncio.run(run())


def test_json_and_sse_share_admission_and_failure_releases(admission, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def execute(self, request):
        entered.set()
        await release.wait()
        raise ValueError("failed execution")

    monkeypatch.setattr(RunService, "_run_json", execute)
    user = CurrentUser(user_id="alice", username="alice", access_level=1, is_admin=False)

    async def run():
        first = asyncio.create_task(create_run(body(False), user))
        await entered.wait()
        with pytest.raises(HTTPException) as exc:
            await create_run(body(), user)
        assert exc.value.status_code == 409
        release.set()
        with pytest.raises(ValueError):
            await first
        assert not admission

    asyncio.run(run())
