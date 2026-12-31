"""Local sandbox transport for protocol and delivery tests; never calls AGS."""

import base64
from datetime import datetime, timedelta, timezone
import re
import subprocess
import threading
from app.sandbox.locks import SandboxOperations
from types import SimpleNamespace

import pytest
from app.sandbox.manager import SandboxManager
from app.sandbox.provider import SandboxMissing


def settings(tmp_path):
    return SimpleNamespace(
        sandbox_enabled=True, sandbox_max_concurrency=8, sandbox_template="custom-test", sandbox_domain="test.tencentags.com",
        sandbox_api_key="test-only", sandbox_cos_mount="session-files", sandbox_ttl_seconds=120,
        sandbox_command_timeout_seconds=20, sandbox_user="user", agent_backend="deepagents", agent_model="test-model",
        subagents_enabled=False, agent_filesystem_root=str(tmp_path), agent_skills_paths=("skills",),
    )


class MemoryStore:
    def __init__(self):
        self.rows = {}

    def get(self, user, thread):
        row = self.rows.get((user, thread))
        return dict(row) if row else None

    def bind(self, scope, sandbox_id, storage_key, template, domain):
        self.rows[(scope["user_id"], scope["thread_id"])] = dict(
            sandbox_id=sandbox_id, storage_key=storage_key, template=template, domain=domain,
            status="initializing", expires_at=None, last_used_at=None,
        )

    def renewed(self, scope, sandbox_id, ttl, used=True, started_at=None, ready=True):
        row = self.rows[(scope["user_id"], scope["thread_id"])]
        row.update(expires_at=(started_at or datetime.now(timezone.utc)) + timedelta(seconds=ttl))
        if ready:
            row["status"] = "running"
        if used:
            row["last_used_at"] = datetime.now(timezone.utc)

    def state(self, scope, sandbox_id, status):
        self.rows[(scope["user_id"], scope["thread_id"])]["status"] = status


class FakeProvider:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.handles = {}
        self.created = []
        self.renewals = []
        self.error = None

    def validate(self):
        pass

    def create(self, key):
        directory = self.root / key
        directory.mkdir(exist_ok=True)
        skills_directory = self.root / f"instance-{len(self.created)}" / "skills"
        skills_directory.mkdir(parents=True)
        temp_directory = skills_directory.parent / "tmp"
        temp_directory.mkdir()

        def resolve(path):
            if path.startswith("/workspace/"):
                return directory / path.removeprefix("/workspace/")
            if path.startswith("/skills/"):
                return skills_directory / path.removeprefix("/skills/")
            if path.startswith("/tmp/"):
                return temp_directory / path.removeprefix("/tmp/")
            raise ValueError("Unexpected test sandbox path")

        def write(path, content, **kwargs):
            target = resolve(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            if hasattr(content, "read"):
                content = content.read()
            target.write_bytes(content if isinstance(content, bytes) else content.encode())

        def read(path, **kwargs):
            content = resolve(path).read_bytes()
            return iter([content]) if kwargs.get("format") == "stream" else content

        handle = SimpleNamespace(sandbox_id=f"sb-{len(self.created)}", directory=directory,
                                 skills_directory=skills_directory, temp_directory=temp_directory,
                                 files=SimpleNamespace(write=write, read=read),
                                 commands=SimpleNamespace(list=lambda **kwargs: []))
        self.created.append(key)
        self.handles[handle.sandbox_id] = handle
        return handle

    def connect(self, sandbox_id):
        if self.error:
            raise self.error
        if sandbox_id not in self.handles:
            raise SandboxMissing()
        return self.handles[sandbox_id]

    def renew(self, sandbox_id):
        if self.error:
            raise self.error
        if sandbox_id not in self.handles:
            raise SandboxMissing()
        self.renewals.append(sandbox_id)

    def initialize(self, handle, files):
        for path, content in files:
            handle.files.write(path, content)

    def kill(self, sandbox_id):
        self.handles.pop(sandbox_id, None)

    def flush(self, handle):
        pass

    def run(self, handle, command, *, timeout, **kwargs):
        paths = {b"workspace": str(handle.directory).encode(), b"skills": str(handle.skills_directory).encode(),
                 b"tmp": str(handle.temp_directory).encode()}

        def remap(value):
            return re.sub(rb"/(workspace|skills|tmp)(?=/|[^a-zA-Z0-9_.-]|$)", lambda m: paths[m[1]], value)

        translated = remap(command.encode()).decode()

        def translate_encoded(match):
            value = remap(base64.b64decode(match[1]))
            return "base64.b64decode('" + base64.b64encode(value).decode() + "')"

        translated = re.sub(r"base64\.b64decode\('([A-Za-z0-9+/=]+)'\)", translate_encoded, translated)

        def translate_stdin(match):
            try:
                raw = base64.b64decode(match[1], validate=True)
            except ValueError:
                return match[0]
            return base64.b64encode(remap(raw)).decode()

        translated = re.sub(r"(?m)^([A-Za-z0-9+/]+={0,2})$", translate_stdin, translated)
        result = subprocess.run(["bash", "-c", translated], cwd=handle.directory, capture_output=True,
                                text=True, timeout=timeout)
        return SimpleNamespace(stdout=result.stdout.replace(str(handle.directory), "/workspace"),
                               stderr=result.stderr, exit_code=result.returncode)


class FakeGuard:
    def __init__(self, user, thread, run_id):
        self.user_id, self.thread_id, self.run_id = user, thread, run_id
        self.scope = dict(user_id=user, thread_id=thread, run_id=run_id)
        self.operations = SandboxOperations()
        self.lifecycle_lock = threading.Lock()
        self.handle_users = 0
        self.used_sandbox = False
        self.handle = None

    def check(self):
        pass


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    config = settings(tmp_path)
    store, provider = MemoryStore(), FakeProvider(tmp_path)
    manager = SandboxManager(config, store=store, provider=provider)
    guards = {}

    def get_guard(scope):
        key = (scope["user_id"], scope["thread_id"], scope["run_id"])
        return guards.setdefault(key, FakeGuard(*key))

    monkeypatch.setattr("app.sandbox.manager.get_run_guard", get_guard)
    monkeypatch.setattr("app.run_guard.parent_model_options", lambda run_id, user_id, thread_id:
                        getattr(get_guard(dict(run_id=run_id, user_id=user_id, thread_id=thread_id)), "model_options", {}))
    return SimpleNamespace(config=config, store=store, provider=provider, manager=manager, guard=get_guard)


