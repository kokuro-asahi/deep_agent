import asyncio
from datetime import datetime, timedelta, timezone
import threading
from types import SimpleNamespace

import pytest
from deepagents.backends.protocol import SandboxBackendProtocol
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.errors import AppError, ErrorCode
from app.runtime import AgentRuntime
from app.sandbox.backend import TencentSandboxBackend, selected_skills_backend
from app.sandbox.provider import SandboxMissing, TencentProvider
from sandbox_helpers import sandbox, settings


def test_session_reuse_renewal_expiry_and_cos_identity(sandbox):
    a = dict(user_id="alice", thread_id="chat", run_id="run1")
    with sandbox.manager.operation(a) as first:
        first.files.write("/workspace/result.txt", b"persistent")
    row = sandbox.store.get("alice", "chat")
    row_key = ("alice", "chat")
    sandbox.store.rows[row_key]["expires_at"] -= timedelta(seconds=50)
    with sandbox.manager.operation({**a, "run_id": "run2"}) as reused:
        assert reused is first
    assert sandbox.store.get(*row_key)["expires_at"] > row["expires_at"]
    sandbox.provider.kill(first.sandbox_id)
    with sandbox.manager.operation({**a, "run_id": "run3"}) as rebuilt:
        assert rebuilt.sandbox_id != first.sandbox_id
        assert rebuilt.files.read("/workspace/result.txt") == b"persistent"
    assert sandbox.provider.created == ["chat"] * 2
    with sandbox.manager.operation(dict(user_id="bob", thread_id="bob_chat", run_id="run4")) as other:
        assert other.directory != first.directory
    with sandbox.manager.operation(dict(user_id="alice", thread_id="other", run_id="run5")) as other:
        assert other.directory != first.directory


def test_network_error_does_not_create_or_falsely_renew(sandbox):
    scope = dict(user_id="alice", thread_id="chat", run_id="a")
    with sandbox.manager.operation(scope):
        pass
    before = sandbox.store.get("alice", "chat")
    sandbox.provider.error = TimeoutError("signed-secret-url")
    with pytest.raises(AppError, match="操作未完成") as exc:
        with sandbox.manager.operation({**scope, "run_id": "b"}):
            pass
    assert "signed-secret-url" not in str(exc.value)
    assert len(sandbox.provider.created) == 1
    assert sandbox.store.get("alice", "chat")["expires_at"] == before["expires_at"]


class SandboxModel(FakeMessagesListChatModel):
    received: list = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, **kwargs):
        self.received.append(messages[0].text)
        return super()._generate(messages, **kwargs)


def test_cached_graph_is_lazy_and_separates_users_and_python_files(sandbox, monkeypatch):
    def call(name, args, call_id):
        return AIMessage(content="", tool_calls=[dict(name=name, args=args, id=call_id)])

    model = SandboxModel(responses=[
        call("write_file", dict(file_path="/workspace/x.py", content="print('alice')\n"), "write"),
        call("execute", dict(command="python /workspace/x.py"), "exec"),
        AIMessage(content="done"),
        call("execute", dict(command="test ! -e /workspace/x.py && echo isolated"), "isolated"),
        AIMessage(content="done"),
    ])
    runtime = AgentRuntime(sandbox.config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = sandbox.manager
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    graph = runtime.get_agent([])
    assert graph is runtime.get_agent([])
    assert not sandbox.provider.created
    results = []
    for user in ("alice", "bob"):
        thread_id = f"{user}_chat"
        config = runtime.config(user, thread_id)
        config["configurable"]["sandbox_scope"] = dict(user_id=user, thread_id=thread_id, run_id=user)
        results.append(graph.invoke({"messages": [{"role": "user", "content": "test"}]}, config))
    callbacks = [m for m in results[0]["messages"] if m.type == "tool"]
    assert any("alice" in m.text for m in callbacks)
    assert any("isolated" in m.text for m in results[1]["messages"] if m.type == "tool")
    assert len(set(sandbox.provider.created)) == 2


def test_skills_are_selected_readonly_and_discovery_does_not_create(sandbox, tmp_path, monkeypatch):
    for name in ("selected", "hidden"):
        directory = tmp_path / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Test skill.\n---\nhello")
    catalog, files = selected_skills_backend(sandbox.config, ["selected"])
    assert [entry["path"] for entry in catalog.ls("/").entries] == ["/selected/"]
    assert catalog.write("/selected/SKILL.md", "changed").error
    assert catalog.edit("/selected/SKILL.md", "hello", "bad").error
    assert catalog.delete("/selected/SKILL.md").error
    assert catalog.download_files(["/hidden/SKILL.md"])[0].error
    assert files[0][0] == "/skills/selected/SKILL.md"
    runtime = AgentRuntime(sandbox.config)
    runtime.checkpointer = InMemorySaver()
    runtime.sandbox_manager = sandbox.manager
    model = SandboxModel(responses=[AIMessage(content="hello")])
    monkeypatch.setattr(runtime, "create_model", lambda: model)
    monkeypatch.setattr("app.runtime.get_agent_tools", lambda skills: [])
    graph = runtime.get_agent(["selected"])
    config = runtime.config("user", "chat")
    graph.invoke({"messages": [{"role": "user", "content": "hello"}]}, config)
    assert "/skills/selected/SKILL.md" in model.received[-1]
    assert "hidden" not in model.received[-1]
    assert not sandbox.provider.created
    child = runtime.deep_agent_kwargs(["/skills/selected/"], ("selected",), child=True)
    assert not isinstance(child["backend"].default, SandboxBackendProtocol)


def test_backend_rejects_missing_context(sandbox):
    backend = TencentSandboxBackend(sandbox.manager)
    with pytest.raises(AppError, match="上下文"):
        backend.execute("echo should-not-run")
    assert not sandbox.provider.created


def test_skill_upload_budget_is_configurable_and_shared(sandbox, tmp_path):
    for name in ("first", "second"):
        directory = tmp_path / "skills" / name
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(f"---\nname: {name}\ndescription: Test.\n---\n")
        (directory / "asset.bin").write_bytes(b"x" * 600)
    sandbox.config.sandbox_skills_max_bytes = 1024
    assert selected_skills_backend(sandbox.config, ("first",))[1]
    with pytest.raises(ValueError, match="SANDBOX_SKILLS_MAX_BYTES"):
        selected_skills_backend(sandbox.config, ("first", "second"))
    sandbox.config.sandbox_skills_max_bytes = 2048
    assert len(selected_skills_backend(sandbox.config, ("first", "second"))[1]) == 4


def test_file_protocol_and_standalone_skill_execution(sandbox):
    backend = TencentSandboxBackend(sandbox.manager, (("/skills/test/scripts/check.py", b"print('SKILL_OK')"),))
    config = {"configurable": {"sandbox_scope": dict(user_id="a", thread_id="chat", run_id="run")}}

    def exercise(_):
        assert backend.write("/workspace/nested/a.txt", "first\nsecond\n").error is None
        assert backend.edit("/workspace/nested/a.txt", "second", "changed").error is None
        assert "changed" in str(backend.read("/workspace/nested/a.txt").file_data)
        assert backend.glob("*.txt", "/workspace").matches
        assert backend.grep("changed", "/workspace").matches
        assert backend.ls("/workspace/nested").entries
        assert backend.upload_files([("/workspace/data.bin", b"\x00\xff\x10")])[0].error is None
        assert backend.download_files(["/workspace/data.bin"])[0].content == b"\x00\xff\x10"
        assert backend.execute("python /skills/test/scripts/check.py").output.strip() == "SKILL_OK"
        assert backend.write("/tmp/should-not-persist", "no").error
        assert backend.write("/workspace/large.txt", "A" * 200_000).error is None
        assert backend.edit("/workspace/large.txt", "A" * 200_000, "B").error is None
        assert backend.download_files(["/workspace/large.txt"])[0].content == b"B"
        assert backend.delete("/workspace/nested/a.txt").error is None

    RunnableLambda(exercise).invoke(None, config)


def test_heartbeat_only_renews_used_instances_near_expiry(sandbox):
    scope = dict(user_id="a", thread_id="chat", run_id="run")
    with sandbox.manager.operation(scope):
        pass
    guard = sandbox.guard(scope)
    calls = len(sandbox.provider.renewals)
    sandbox.manager.heartbeat(guard)
    assert len(sandbox.provider.renewals) == calls
    sandbox.store.rows[("a", "chat")]["expires_at"] = datetime.now(timezone.utc) + timedelta(seconds=10)
    sandbox.manager.heartbeat(guard)
    assert len(sandbox.provider.renewals) == calls + 1


def test_provider_mount_contract_and_control_plane_errors(tmp_path, monkeypatch):
    e2b = pytest.importorskip("e2b")
    provider = TencentProvider(settings(tmp_path))
    seen = {}

    def create(**kwargs):
        seen.update(kwargs)
        return "handle"

    monkeypatch.setattr(e2b.Sandbox, "create", create)
    assert provider.create("session-key") == "handle"
    assert seen["domain"] == "test.tencentags.com"
    assert seen["metadata"] == {"thread_id": "session-key"}
    for unsafe in ("../other", "a/b", "", "UpperCase", "a" * 129):
        with pytest.raises(ValueError, match="复用键"):
            provider.create(unsafe)

    from e2b.api.client.api.sandboxes import (
        get_sandboxes_sandbox_id, post_sandboxes_sandbox_id_timeout,
    )
    missing = SimpleNamespace(status_code=404)
    monkeypatch.setattr(post_sandboxes_sandbox_id_timeout, "sync_detailed", lambda *a, **k: missing)
    monkeypatch.setattr(get_sandboxes_sandbox_id, "sync_detailed", lambda *a, **k: missing)
    with pytest.raises(SandboxMissing):
        provider.renew("old")
    with pytest.raises(SandboxMissing):
        provider.connect("old")
    monkeypatch.setattr(e2b.Sandbox, "kill", lambda *a, **k: True)
    provider.kill("old")


@pytest.mark.parametrize("status", [400, 401, 403, 429, 500])
def test_control_failures_never_mean_instance_missing(tmp_path, monkeypatch, status):
    pytest.importorskip("e2b")
    from e2b.api.client.api.sandboxes import get_sandboxes_sandbox_id

    response = SimpleNamespace(status_code=status, content=b'{"message":"control failure"}')
    monkeypatch.setattr(get_sandboxes_sandbox_id, "sync_detailed", lambda *a, **k: response)
    provider = TencentProvider(settings(tmp_path))
    with pytest.raises(Exception) as exc:
        provider.connect("old")
    assert not isinstance(exc.value, SandboxMissing)


def test_provider_reconnect_does_not_resume_or_change_timeout(tmp_path, monkeypatch):
    e2b = pytest.importorskip("e2b")
    provider = TencentProvider(settings(tmp_path))
    monkeypatch.setattr(provider, "info", lambda _: SimpleNamespace(
        state="running", sandbox_domain="test.tencentags.com", envd_version="0.5.14",
        _envd_access_token="test-token"))

    def forbidden(*a, **k):
        raise AssertionError("Reattach must not auto-resume or modify timeout")

    monkeypatch.setattr(e2b.Sandbox, "connect", forbidden)
    monkeypatch.setattr(e2b.Sandbox, "set_timeout", forbidden)
    handle = provider.connect("existing")
    assert handle.sandbox_id == "existing"
    assert handle.connection_config.sandbox_headers["X-Access-Token"] == "test-token"


def test_command_result_timeout_is_specific_and_never_retried(tmp_path):
    e2b = pytest.importorskip("e2b")
    provider = TencentProvider(settings(tmp_path))
    calls = []
    failure = e2b.TimeoutException("untrusted SDK error https://example.test/?token=secret")

    def run(*args, **kwargs):
        calls.append(kwargs)
        raise failure

    handle = SimpleNamespace(commands=SimpleNamespace(run=run))
    with pytest.raises(AppError) as exc:
        provider.run(handle, "curl https://example.test", timeout=20)
    assert len(calls) == 1
    assert exc.value.code == ErrorCode.TOOL_CALL_FAILED
    assert not exc.value.retryable
    assert "20 秒" in exc.value.message
    assert "未自动重试" in exc.value.message
    assert "secret" not in exc.value.message
    assert exc.value.__cause__ is failure


@pytest.mark.parametrize("exit_code", [1, 124, 137])
def test_command_exit_is_returned_to_agent(tmp_path, exit_code):
    e2b = pytest.importorskip("e2b")
    provider = TencentProvider(settings(tmp_path))
    failure = e2b.CommandExitException(stdout="partial output", stderr="failure", exit_code=exit_code, error=None)

    def run(*args, **kwargs):
        raise failure

    handle = SimpleNamespace(commands=SimpleNamespace(run=run))
    assert provider.run(handle, "false", timeout=20) is failure


def test_execute_reports_effective_timeout_and_preserves_output(sandbox, monkeypatch):
    backend = TencentSandboxBackend(sandbox.manager)
    seen = []

    def run(handle, command, *, timeout):
        seen.append(timeout)
        return SimpleNamespace(stdout="partial output", stderr="", exit_code=124)

    monkeypatch.setattr(sandbox.provider, "run", run)
    config = {"configurable": {"sandbox_scope": dict(user_id="a", thread_id="chat", run_id="run")}}
    response = RunnableLambda(lambda _: backend.execute("sleep 100", timeout=400)).invoke(None, config)
    assert seen == [20]
    assert response.exit_code == 124
    assert "partial output" in response.output and "20 秒" in response.output


def test_cancelling_sync_invoke_waits_before_releasing_lock():
    from app.agent import join_thread
    entered, release, finished = threading.Event(), threading.Event(), []

    def operation():
        entered.set()
        release.wait(5)
        finished.append(True)

    async def run():
        task = asyncio.create_task(join_thread(operation))
        await asyncio.to_thread(entered.wait, 2)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished

    asyncio.run(run())


@pytest.mark.parametrize("limit,first_write,second_path,second_write,parallel", [
    (2, False, "/workspace/subtasks/sub_a/file", False, True),
    (2, True, "/workspace/subtasks/sub_a/file", False, False),
    (2, True, "/workspace/subtasks/sub_a/file", True, False),
    (2, True, "/workspace/subtasks", False, False),
    (2, False, None, True, False),
    (1, False, "/workspace/subtasks/sub_b/file", False, False),
])
def test_sandbox_admission(sandbox, limit, first_write, second_path, second_write, parallel):
    from concurrent.futures import ThreadPoolExecutor

    sandbox.config.sandbox_max_concurrency = limit
    scope = dict(user_id="a", thread_id="chat", run_id="run")
    entered = threading.Event()
    started = threading.Event()

    def second():
        started.set()
        with sandbox.manager.operation(scope, path=second_path, write=second_write):
            entered.set()

    with ThreadPoolExecutor(1) as pool:
        with sandbox.manager.operation(scope, path="/workspace/subtasks/sub_a/x", write=first_write):
            future = pool.submit(second)
            if parallel:
                assert entered.wait(3)
            else:
                assert started.wait(2)
                assert not entered.wait(0.1)
        future.result(timeout=3)
        assert entered.is_set()


def test_finish_waits_and_prevents_reopening_after_failure(sandbox):
    from concurrent.futures import ThreadPoolExecutor

    scope = dict(user_id="a", thread_id="chat", run_id="run")
    guard = sandbox.guard(scope)
    with ThreadPoolExecutor(1) as pool:
        with pytest.raises(AppError):
            with sandbox.manager.operation(scope, path="/workspace/subtasks/sub_a/x"):
                cleanup = pool.submit(sandbox.manager.finish_run, guard)
                with pytest.raises(TimeoutError):
                    cleanup.result(timeout=0.1)
                raise TimeoutError("failed file operation")
        cleanup.result(timeout=3)
    assert guard.handle is None
    with pytest.raises(AppError, match="本次沙箱执行已结束"):
        with sandbox.manager.operation(scope):
            pytest.fail("reopened a finished Run")


def test_recover_missing_input_path(sandbox):
    backend = TencentSandboxBackend(sandbox.manager)
    config = {"configurable": {"sandbox_scope": dict(user_id="a", thread_id="chat", run_id="run")}}

    def exercise(_):
        key = "1234567890abcdef" * 4
        path = f"/workspace/parsed/{key}/word-text-v2/result/document.md"
        assert not backend.write(path, "correct file").error
        wrong = path.replace(key, key[:52] + key[24:])
        assert "correct file" in str(backend.read(wrong).file_data)
        assert backend.ls(wrong.rsplit("/", 1)[0]).entries
        other = key[:20] + "0" + key[21:]
        assert not backend.write(path.replace(key, other), "other file").error
        error = backend.read(wrong).error
        assert key in error and other in error
        assert not backend.write("/workspace/inputs/01/document.md", "short file").error
        assert "short file" in str(backend.read("/workspace/inputs/1/document.md").file_data)
        assert backend.read("/workspace/inputs/02/document.md").error

    RunnableLambda(exercise).invoke(None, config)
