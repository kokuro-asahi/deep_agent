import asyncio
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from app.background_runs import BackgroundRuns, subscribe_run


class MemoryEvents:
    def __init__(self):
        self.events = []
        self.run = {"run_id": "run", "user_id": "alice", "thread_id": "chat", "status": "running"}

    def append(self, run_id, events):
        self.events.extend({"sequence": sequence, "event": event, "data": data} for sequence, event, data in events)

    def read(self, user, run_id, after, limit=200):
        if user != "alice":
            return []
        return [event for event in self.events if event["sequence"] > after][:limit]

    def get_run(self, user, run_id):
        return self.run if user == "alice" else None


def test_disconnect_and_slow_subscribers_do_not_stop_parent_or_child(monkeypatch):
    monkeypatch.setattr("app.background_runs.POLL_SECONDS", 0.001)
    store = MemoryEvents()
    manager = BackgroundRuns(store)
    context = ContextVar("background-test", default="outside")

    async def run():
        child_started, release = asyncio.Event(), asyncio.Event()
        finished = []

        class Service:
            _run_guard = SimpleNamespace(run_id="run", thread_id="chat")

            async def prepare_run(self, request):
                pass

            async def initialize_stream(self, request):
                pass

            async def run_stream(self, request):
                token = context.set("inside")
                try:
                    yield "run.started", {"run_id": "run"}
                    async def child():
                        child_started.set()
                        await release.wait()
                        return "子任务完成"
                    result = await asyncio.create_task(child())
                    assert context.get() == "inside"
                    yield "message.delta", {"run_id": "run", "text": result}
                    store.run.update(status="completed", message=result)
                    yield "run.completed", store.run.copy()
                finally:
                    context.reset(token)

            async def finish_run(self):
                finished.append(True)

        await manager.submit(Service(), SimpleNamespace(user_id="alice"))
        owner = manager.tasks["run"]
        await child_started.wait()
        first = subscribe_run("alice", "run", store=store)
        second = subscribe_run("alice", "run", store=store)
        assert "id: 1" in await anext(first)
        assert "run.started" in await anext(second)
        await first.aclose()
        await second.aclose()
        assert not owner.done()
        assert not finished
        release.set()
        await owner
        assert finished
        assert context.get() == "outside"
        restored = "".join([event async for event in subscribe_run("alice", "run", after=1, store=store)])
        assert "子任务完成" in restored
        assert "run.completed" in restored
        assert "run.started" not in restored
        assert not manager.tasks

    asyncio.run(run())


def test_failed_producer_persists_error_and_releases_service(monkeypatch):
    from app.business_store import business_store
    failures, cleanup = [], []
    usage = {"input_tokens": 15, "output_tokens": 3, "total_tokens": 18, "cached_input_tokens": 4}
    monkeypatch.setattr(business_store, "fail_run", lambda *args: failures.append(args))

    async def run():
        class Service:
            _run_guard = SimpleNamespace(run_id="run", thread_id="chat")
            _stream_usage = usage

            async def prepare_run(self, request): pass
            async def initialize_stream(self, request): pass
            async def finish_run(self): cleanup.append(True)

            async def run_stream(self, request):
                yield "run.started", {"run_id": "run"}
                raise ValueError("execution failed")

        store = MemoryEvents()
        manager = BackgroundRuns(store)
        await manager.submit(Service(), SimpleNamespace(user_id="alice"))
        await manager.tasks["run"]
        assert cleanup and failures
        assert store.events[-1]["event"] == "run.failed"
        assert store.events[-1]["data"]["error"]["message"] == "execution failed"
        assert store.events[-1]["data"]["usage"] == usage
        assert failures[0][-1] == usage

    asyncio.run(run())


@pytest.mark.parametrize('persist_failure', [False, True])
def test_request_key_is_redacted_in_background_errors_and_logs(monkeypatch, caplog, persist_failure):
    from pydantic import SecretStr
    from app.business_store import business_store
    from app.credential_redaction import model_credentials, redact_credentials
    from app.observability import _error_payload

    key = 'sk-private-background-request-key'
    failures, audits = [], []
    def fail_run(*args):
        failures.append(args)
        if persist_failure:
            raise RuntimeError('failure while persisting error')

    monkeypatch.setattr(business_store, 'fail_run', fail_run)

    async def run():
        class Service:
            _run_guard = SimpleNamespace(run_id='run', thread_id='chat')

            async def prepare_run(self, request): pass
            async def initialize_stream(self, request): pass
            async def finish_run(self): pass

            async def run_stream(self, request):
                yield 'run.started', {'run_id': 'run'}
                error = ValueError(f'Model provider rejected {key}')
                audits.append(_error_payload(error))
                raise error

        store = MemoryEvents()
        manager = BackgroundRuns(store)
        with model_credentials(SecretStr(key)):
            await manager.submit(Service(), SimpleNamespace(user_id='alice'))
            owner = manager.tasks['run']
        assert redact_credentials(key) == key  # The submitting request is cleared.
        await owner
        assert key not in str(store.events)
        if not persist_failure:
            assert 'MODEL_PROVIDER_FAILED' in str(store.events)
            assert 'Model provider rejected' not in str(store.events)

    asyncio.run(run())
    assert key not in str(failures) + str(audits) + caplog.text
    assert '[REDACTED]' in str(audits)


def test_shutdown_drains_execution_before_closing_dependencies(monkeypatch):
    from app.business_store import business_store
    failures, cleanup = [], []
    monkeypatch.setattr(business_store, "fail_run", lambda *args: failures.append(args))

    async def run():
        started = asyncio.Event()

        class Service:
            _run_guard = SimpleNamespace(run_id="run", thread_id="chat")

            async def prepare_run(self, request): pass
            async def initialize_stream(self, request): pass
            async def finish_run(self): cleanup.append(True)

            async def run_stream(self, request):
                yield "run.started", {}
                started.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleanup.append("generator-closed")

        manager = BackgroundRuns(MemoryEvents())
        await manager.submit(Service(), SimpleNamespace(user_id="alice"))
        await started.wait()
        await manager.stop()
        assert "generator-closed" in cleanup
        assert failures[0][2] == "服务停止，任务执行已中断"
        assert not manager.tasks

    asyncio.run(run())


def test_restart_snapshot_and_ownership_do_not_reexecute_work():
    async def run():
        store = MemoryEvents()
        store.run.update(status="failed", error={"message": "服务进程中断，任务未完成"})
        restored = "".join([event async for event in subscribe_run("alice", "run", after=100, store=store)])
        assert "run.snapshot" in restored
        assert "服务进程中断" in restored
        assert [event async for event in subscribe_run("bob", "run", store=store)] == []

    asyncio.run(run())
