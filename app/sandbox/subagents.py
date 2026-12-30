"""Task-scoped file access to the parent's sandbox, without a shell tool."""

from contextlib import contextmanager
import json
from pathlib import PurePosixPath
import re
import shlex

from deepagents.backends.protocol import (
    BackendProtocol, DeleteResult, EditResult, ExecuteResponse, FileDownloadResponse,
    FileUploadResponse, GlobResult, GrepResult, LsResult, ReadResult, WriteResult,
)
from deepagents.backends.sandbox import BaseSandbox
from app.task_contract import parse_task_contract


MAX_FILE_BYTES = 10 * 1024 * 1024


def task_directory(task_id):
    if not re.fullmatch(r"sub_[A-Za-z0-9]+", task_id):
        raise ValueError("Invalid subtask identifier")
    return f"/workspace/subtasks/{task_id}"


def material_paths(instructions):
    """Only paths explicitly supplied by the parent grant input access.

    Backticks support names containing spaces or parentheses. Unquoted paths
    stop at explanatory punctuation, including Chinese parentheses. A trailing
    slash grants access to a directory tree; otherwise the grant covers exactly
    one path.
    """
    paths = re.findall(r"`(/workspace/[^`\n]+)`|(/workspace/[^\s`\"'<>\[\]{}()（），。；：、]+)", instructions)
    return tuple(dict.fromkeys(quoted or bare.rstrip(",;.") for quoted, bare in paths))


class _FileTransport(BaseSandbox):
    """Use upstream file algorithms under an already-held operation lock."""

    def __init__(self, manager, sandbox):
        self.manager, self.sandbox = manager, sandbox

    @property
    def id(self):
        return self.sandbox.sandbox_id

    def execute(self, command, *, timeout=None):
        limit = min(timeout or 30, self.manager.settings.sandbox_command_timeout_seconds)
        result = self.manager.provider.run(self.sandbox, command, timeout=limit)
        return ExecuteResponse(output=result.stdout + result.stderr, exit_code=result.exit_code, truncated=False)

    def batch_edit(self, file_path, edits):
        from app.sandbox.batch_edit import apply_edits
        return apply_edits(self, file_path, edits)

    def upload_files(self, files):
        responses = []
        for path, content in files:
            self.sandbox.files.write(path, content, user=self.manager.settings.sandbox_user, request_timeout=30)
            responses.append(FileUploadResponse(path=path))
        return responses

    def download_files(self, paths):
        return [FileDownloadResponse(path=path, content=bytes(self.sandbox.files.read(
            path, format="bytes", user=self.manager.settings.sandbox_user, request_timeout=30,
        ))) for path in paths]


class SubagentWorkspaceBackend(BackendProtocol):
    """Immutable task identity; never cache this backend across tasks.

    There is deliberately no execute method. File operations use reviewed
    commands internally, and every operation rechecks the task's live lease.
    """

    def __init__(self, manager, row, worker_id, store, skill_files=()):
        self.manager, self.store, self.skill_files = manager, store, skill_files
        self.scope = {key: row[key] for key in ("user_id", "thread_id", "context_version", "task_id")}
        self.scope.update(run_id=row["parent_run_id"], worker_id=worker_id)
        self.directory = task_directory(row["task_id"])
        contract = parse_task_contract(row["instructions"])
        self.active_skill_ids = tuple(row.get("active_skill_ids") or ())
        self.novel_card = None
        self.reply_only = contract is not None and contract.delivery == "reply"
        self.inputs = (tuple(item.path for item in contract.inputs) if contract is not None
                       else material_paths(row["instructions"]))

    def preflight_inputs(self, contract):
        """Check declared required material before spending model calls."""
        # Skill reads use the same read-only routes as AgentRuntime.get_subagent.
        catalog = None
        for item in contract.inputs:
            if not item.path.startswith("/skills/"):
                continue
            if PurePosixPath(item.path).parts[2] not in self.active_skill_ids:
                raise ValueError(f"未启用输入文件所属技能：{item.path}")
            if not item.required:
                continue
            if catalog is None:
                from app.sandbox.backend import skill_catalog
                from app.sandbox.skill_packages import selected_sources
                catalog = skill_catalog(selected_sources(self.manager.settings, self.active_skill_ids))
            skill_path = item.path.removeprefix("/skills")
            if skill_path == "/小说改编开发助手/references/chunk_extract_card.md":
                card = catalog.read(skill_path, limit=2000)
                if not card.error and card.file_data and card.file_data.get("content"):
                    self.novel_card = card.file_data["content"]
                    continue
            if catalog.read(skill_path, limit=1).error:
                raise ValueError(f"必读输入不可用：{item.path}；技能文件不存在或不可读取")

        failure = None
        with self._operation(None) as transport:
            for item in contract.inputs:
                if not item.required or item.path.startswith("/skills/"):
                    continue
                path = self._path(item.path)
                try:
                    self._check_path(transport, path)
                    program = "\n".join([
                        "import pathlib",
                        f"p=pathlib.Path({path!r})",
                        "assert p.is_dir()" if item.path.endswith("/") else "assert p.is_file()",
                        "next(p.iterdir(), None)" if item.path.endswith("/") else "p.open('rb').close()",
                    ])
                    if transport.execute("python3 -c " + shlex.quote(program)).exit_code:
                        raise PermissionError("材料不存在或不可读取")
                except PermissionError as exc:
                    failure = f"必读输入不可用：{item.path}；{exc}"
                    break
        # Expected input gaps are domain failures, not sandbox transport errors.
        if failure is not None:
            raise ValueError(failure)

    def _path(self, path, *, write=False):
        if write and self.reply_only:
            raise PermissionError("仅回复任务不能写入文件")
        p = PurePosixPath(path)
        if (not p.is_absolute() or ".." in p.parts or "\\" in path
                or any(ord(c) < 32 for c in path) or not p.is_relative_to("/workspace")):
            raise PermissionError("路径必须位于本次任务获准访问的沙箱工作区")
        own = p.is_relative_to(self.directory)
        allowed = own or (not write and any(
            str(p) == value.rstrip("/") or (value.endswith("/") and p.is_relative_to(value))
            for value in self.inputs
        ))
        if not allowed or (write and str(p) == self.directory):
            hint = "请使用成果目录下的完整文件路径" if write else "请直接指定获准的输入文件完整路径，不能搜索其父目录"
            raise PermissionError(f"只能读取分派描述中的材料，并在 {self.directory}/ 下写入成果。{hint}")
        return str(p)

    def _check_path(self, transport, path, recursive=False):
        # Check canonical paths in the remote sandbox, never on the host.
        # Reject links even when they point within /workspace: a task must not
        # turn its private output directory into an alias for another task.
        p = PurePosixPath(path)
        directory_allowed = p.is_relative_to(self.directory) or any(
            value.endswith("/") and p.is_relative_to(value) for value in self.inputs
        )
        program = "\n".join([
            "import os,pathlib,stat",
            f"p=pathlib.Path({path!r})",
            "assert p.resolve() == p, 'Symbolic links are not allowed'",
            f"assert not p.is_dir() or {directory_allowed!r}, 'Directory requires a trailing-slash grant'",
            f"assert not p.is_file() or p.stat().st_size <= {MAX_FILE_BYTES}, 'File too large'",
            "assert not p.exists() or p.is_file() or p.is_dir(), 'Not a regular file'",
            f"if {recursive!r} and p.is_dir():",
            "    count=0",
            "    for base,dirs,files in os.walk(p,followlinks=False):",
            "        for name in dirs+files:",
            "            item=pathlib.Path(base)/name",
            "            assert not item.is_symlink(), 'Symbolic links are not allowed'",
            "            assert item.is_dir() or stat.S_ISREG(item.stat().st_mode), 'Not a regular file'",
            "            count+=1",
            "            assert count<=10000, 'Directory too large; narrow the path'",
        ])
        if transport.execute("python3 -c " + shlex.quote(program)).exit_code:
            raise PermissionError("文件路径不可用、包含符号链接或超出读取范围限制")

    @contextmanager
    def _operation(self, path=None, *, write=False):
        self.store.check_workspace_access(self.scope)
        with self.manager.operation(self.scope, self.skill_files, path=path, write=write) as sandbox:
            # Another file operation may have held the parent's lock while
            # this task was cancelled or its context was reset.
            self.store.check_workspace_access(self.scope)
            yield _FileTransport(self.manager, sandbox)

    def _call(self, action, result_type, path, *args, write=False, recursive=False, **kwargs):
        try:
            path = self._path(path, write=write)
            with self._operation(path, write=write) as transport:
                # Expected permission failures must remain recoverable tool
                # results, rather than being wrapped as SDK transport errors.
                try:
                    self._check_path(transport, path, recursive)
                    return getattr(transport, action)(path, *args, **kwargs)
                except PermissionError as exc:
                    return result_type(error=str(exc))
        except PermissionError as exc:
            return result_type(error=str(exc))

    def ls(self, path):
        return self._call("ls", LsResult, path)

    def read(self, file_path, offset=0, limit=2000):
        return self._call("read", ReadResult, file_path, offset, limit)

    def write(self, file_path, content):
        if len(content.encode()) > MAX_FILE_BYTES:
            return WriteResult(error="单个任务文件不能超过 10 MiB")
        return self._call("write", WriteResult, file_path, content, write=True)

    def edit(self, file_path, old_string, new_string, replace_all=False):
        if len(new_string.encode()) > MAX_FILE_BYTES:
            return EditResult(error="单个任务文件不能超过 10 MiB")
        return self._call("edit", EditResult, file_path, old_string, new_string, replace_all, write=True)

    def batch_edit(self, file_path, edits):
        return self._call("batch_edit", EditResult, file_path, edits, write=True)

    def delete(self, file_path):
        return DeleteResult(error="子任务文件不提供删除操作")

    def glob(self, pattern, path=None):
        # BaseSandbox takes pattern before path, unlike the path-first methods.
        try:
            path = self._path(path or self.directory)
            with self._operation(path) as transport:
                try:
                    self._check_path(transport, path, recursive=True)
                    return transport.glob(pattern, path)
                except PermissionError as exc:
                    return GlobResult(error=str(exc))
        except PermissionError as exc:
            return GlobResult(error=str(exc))

    def grep(self, pattern, path=None, glob=None, **kwargs):
        try:
            path = self._path(path or self.directory)
            with self._operation(path) as transport:
                try:
                    self._check_path(transport, path, recursive=True)
                    return transport.grep(pattern, path, glob, **kwargs)
                except PermissionError as exc:
                    return GrepResult(error=str(exc))
        except PermissionError as exc:
            return GrepResult(error=str(exc))

    def upload_files(self, files):
        results = []
        for path, content in files:
            try:
                path = self._path(path, write=True)
                if len(content) > MAX_FILE_BYTES:
                    raise PermissionError("单个任务文件不能超过 10 MiB")
                with self._operation(path, write=True) as transport:
                    try:
                        self._check_path(transport, path)
                        error = transport._write_preflight(path)
                        results.extend([FileUploadResponse(path=path, error=error.error)] if error
                                       else transport.upload_files([(path, content)]))
                    except PermissionError as exc:
                        results.append(FileUploadResponse(path=path, error=str(exc)))
            except PermissionError as exc:
                results.append(FileUploadResponse(path=path, error=str(exc)))
        return results

    def download_files(self, paths):
        results = []
        for path in paths:
            try:
                path = self._path(path)
                with self._operation(path) as transport:
                    try:
                        self._check_path(transport, path)
                        results.extend(transport.download_files([path]))
                    except PermissionError as exc:
                        results.append(FileDownloadResponse(path=path, error=str(exc)))
            except PermissionError as exc:
                results.append(FileDownloadResponse(path=path, error=str(exc)))
        return results

    def inventory(self):
        with self._operation(self.directory) as transport:
            self._check_path(transport, self.directory, recursive=True)
            program = "\n".join([
                "import json,os,pathlib",
                f"root=pathlib.Path({self.directory!r})",
                "files=[]",
                "for base,dirs,names in os.walk(root):",
                "    dirs[:]=sorted(d for d in dirs if d!='.internal')",
                "    for name in sorted(names):",
                "        p=pathlib.Path(base)/name",
                "        files.append({'path':str(p),'size_bytes':p.stat().st_size})",
                "        assert len(files)<=1000, 'Too many output files'",
                "print(json.dumps(files))",
            ])
            result = transport.execute("python3 -c " + shlex.quote(program))
            if result.exit_code:
                raise RuntimeError("子任务文件清单读取失败")
            self.manager.provider.flush(transport.sandbox)
            return json.loads(result.output)


# Cancellation must wait for the synchronous sandbox operation to finish before
# the parent releases its RunGuard or another run can reuse the workspace.
def _async_method(name):
    async def call(self, *args, **kwargs):
        from app.agent import join_thread
        return await join_thread(getattr(self, name), *args, **kwargs)
    return call


for _name in ("ls", "read", "write", "edit", "delete", "glob", "grep", "upload_files", "download_files"):
    setattr(SubagentWorkspaceBackend, "a" + _name, _async_method(_name))
