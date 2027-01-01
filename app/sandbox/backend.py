"""DeepAgents 0.7.58 protocol adapter and selected, read-only skills view."""

from functools import wraps
import json
from inspect import signature
from pathlib import PurePosixPath
import shlex
import re

from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import (
    BackendProtocol, DeleteResult, EditResult, ExecuteResponse, FileDownloadResponse,
    FileUploadResponse, GlobResult, GrepResult, LsResult, ReadResult, WriteResult,
)
from deepagents.backends.sandbox import BaseSandbox
from langgraph.config import get_config

from app.sandbox.edit_validation import UNCHANGED_EDIT, unchanged_edit, validate_write

from app.errors import AppError, ErrorCode


async def _run_file_tool(method, *args, **kwargs):
    from app.agent import join_thread
    return await join_thread(method, *args, **kwargs)


def execution_scope():
    try:
        scope = get_config().get("configurable", {}).get("sandbox_scope")
    except RuntimeError:
        scope = None
    if not isinstance(scope, dict) or not all(scope.get(key) for key in ("user_id", "thread_id", "run_id")):
        raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "缺少已认证的主 Agent 沙箱上下文")
    return scope


class EmptySkillsBackend(BackendProtocol):
    def ls(self, path):
        return LsResult(entries=[])

    def read(self, file_path, offset=0, limit=2000):
        return ReadResult(error="File not found")

    def glob(self, pattern, path=None):
        return GlobResult(matches=[])

    def grep(self, pattern, path=None, glob=None, **kwargs):
        return GrepResult(matches=[])

    def download_files(self, paths):
        return [FileDownloadResponse(path=p, error="file_not_found") for p in paths]

    def write(self, file_path, content):
        return WriteResult(error="Skills are read-only")

    def edit(self, file_path, old_string, new_string, replace_all=False):
        return EditResult(error="Skills are read-only")

    def delete(self, file_path):
        return DeleteResult(error="Skills are read-only")

    def upload_files(self, files):
        return [FileUploadResponse(path=p, error="permission_denied") for p, _ in files]


class ReadOnlySkillBackend(FilesystemBackend):
    write = EmptySkillsBackend.write
    edit = EmptySkillsBackend.edit
    delete = EmptySkillsBackend.delete
    upload_files = EmptySkillsBackend.upload_files


def skill_catalog(sources):
    routes = {f"/{skill.id}/": ReadOnlySkillBackend(root_dir=path) for skill, path in sources}
    return CompositeBackend(default=EmptySkillsBackend(), routes=routes)


def selected_skills_backend(settings, active_skill_ids):
    """Explicit export for callers that require a materialized, indexable package."""
    from app.sandbox.skill_packages import plan_upload, selected_sources

    sources = list(selected_sources(settings, active_skill_ids))
    return skill_catalog(sources), tuple(plan_upload(settings, sources))


def session_operation(method):
    parameters = signature(method)
    write = method.__name__ not in {"read", "ls", "glob", "grep", "download_files"}

    @wraps(method)
    def wrapped(self, *args, **kwargs):
        params = parameters.bind(self, None, *args, **kwargs).arguments
        path = params.get("file_path", params.get("path"))
        with self.manager.operation(execution_scope(), self.skill_files, path=path, write=write) as sandbox:
            return method(self, sandbox, *args, **kwargs)
    return wrapped


class TencentSandboxBackend(BaseSandbox):
    """Shared graph adapter; all Session-specific state belongs to RunGuard."""

    def __init__(self, manager, skill_files=()):
        self.manager = manager
        self.skill_files = skill_files

    @property
    def id(self):
        from app.sandbox.manager import session_storage_key
        scope = execution_scope()
        return session_storage_key(scope["user_id"], scope["thread_id"])

    @session_operation
    def execute(self, sandbox, command, *, timeout=None):
        default = self.manager.settings.sandbox_command_timeout_seconds
        limit = default if timeout is None or timeout == 0 else min(timeout, default)
        if limit <= 0:
            raise ValueError("Command timeout must be positive")
        result = self.manager.provider.run(sandbox, command, timeout=limit)
        output = result.stdout
        if result.stderr:
            output += ("\n" if output and not output.endswith("\n") else "") + result.stderr
        if result.exit_code in {124, 137}:
            output += ("\n" if output and not output.endswith("\n") else "")
            output += (f"命令可能超过执行上限（{limit:g} 秒）而被终止；请检查已有文件和进程状态，"
                       "不要盲目重试有外部副作用的命令。")
        return ExecuteResponse(output=output, exit_code=result.exit_code, truncated=False)

    @session_operation
    def upload_files(self, sandbox, files):
        responses = []
        for path, content in files:
            try:
                # This low-level transport also carries BaseSandbox's internal
                # large-edit temporary files. Agent-facing write/edit/delete
                # validate /workspace separately.
                if not PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts:
                    raise ValueError("An absolute sandbox path is required")
                parent = str(PurePosixPath(path).parent)
                result = self.manager.provider.run(sandbox, f"mkdir -p -- {shlex.quote(parent)}", timeout=30)
                if result.exit_code:
                    raise PermissionError("Parent directory is not writable")
                sandbox.files.write(path, content, user=self.manager.settings.sandbox_user, request_timeout=30)
                responses.append(FileUploadResponse(path=path))
            except (ValueError, PermissionError) as exc:
                responses.append(FileUploadResponse(path=path, error=str(exc)))
            except Exception:
                responses.append(FileUploadResponse(path=path, error="File upload failed"))
        return responses

    @session_operation
    def download_files(self, sandbox, paths):
        responses = []
        for path in paths:
            try:
                content = sandbox.files.read(path, format="bytes", user=self.manager.settings.sandbox_user, request_timeout=30)
                responses.append(FileDownloadResponse(path=path, content=bytes(content)))
            except Exception:
                responses.append(FileDownloadResponse(path=path, error="File download failed"))
        return responses

    def _recover_input(self, path, result, retry):
        """Only retry missing, read-only document paths in this session."""
        if not result.error or not result.error.endswith(("file_not_found", "path_not_found")):
            return result
        match = re.fullmatch(
            r"(/workspace/parsed)/([a-f0-9]{12,160})(/[a-z-]+-v[0-9]+/result(?:/(?:document\.md|structure\.json|pages\.json))?/?)"
            r"|(/workspace/inputs)/([0-9]{1,10})(/(?:document\.md|structure\.json|pages\.json)|/?)", path)
        if not match:
            return result
        root, key, suffix = match.groups()[:3] if match[1] else match.groups()[3:]
        listing = super().ls(root)
        ids = [PurePosixPath(item["path"]).name for item in listing.entries or [] if item.get("is_dir")]
        if match[1]:
            ids = [i for i in ids if re.fullmatch("[0-9a-f]{64}", i)]
            candidates = [i for i in ids if key.startswith(i[:12]) and key.endswith(i[-8:])]
        else:
            ids = [i for i in ids if re.fullmatch("[0-9]{2,10}", i)]
            candidates = [i for i in ids if int(i) == int(key)]
        if key in ids:
            return result
        if len(candidates) == 1:
            return retry(root + "/" + candidates[0] + suffix)
        if ids:
            result.error += "，请核对会话中的输入目录：" + ", ".join(
                root + "/" + i for i in sorted(candidates or ids)[:10])
        return result

    # BaseSandbox file helpers consist of several execute/upload round trips.
    # Reserve the directory across all round trips, including nested execute.
    @session_operation
    def read(self, sandbox, file_path, offset=0, limit=2000):
        read = super().read
        return self._recover_input(file_path, read(file_path, offset, limit),
                                   lambda corrected: read(corrected, offset, limit))

    @session_operation
    def ls(self, sandbox, path):
        ls = super().ls
        return self._recover_input(path, ls(path), ls)

    @session_operation
    def glob(self, sandbox, pattern, path=None):
        return super().glob(pattern, path)

    @session_operation
    def grep(self, sandbox, pattern, path=None, glob=None, **kwargs):
        return super().grep(pattern, path, glob, **kwargs)

    async def aread(self, *args, **kwargs):
        return await _run_file_tool(self.read, *args, **kwargs)

    async def als(self, *args, **kwargs):
        return await _run_file_tool(self.ls, *args, **kwargs)

    async def aglob(self, *args, **kwargs):
        return await _run_file_tool(self.glob, *args, **kwargs)

    async def agrep(self, *args, **kwargs):
        return await _run_file_tool(self.grep, *args, **kwargs)

    @session_operation
    def write(self, sandbox, file_path, content):
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return WriteResult(error=str(exc))
        if error := validate_write(file_path, content):
            return WriteResult(error=error)
        return super().write(file_path, content)

    @session_operation
    def edit(self, sandbox, file_path, old_string, new_string, replace_all=False):
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return EditResult(error=str(exc))
        if unchanged_edit(old_string, new_string):
            return EditResult(error=UNCHANGED_EDIT)
        if file_path.lower().endswith((".json", ".py")):
            from app.sandbox.batch_edit import apply_edits
            edits = [dict(old_string=old_string, new_string=new_string, replace_all=replace_all)]
            return apply_edits(self, file_path, edits)
        return super().edit(file_path, old_string, new_string, replace_all)

    @session_operation
    def batch_edit(self, sandbox, file_path, edits):
        from app.sandbox.batch_edit import apply_edits
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return EditResult(error=str(exc))
        return apply_edits(self, file_path, edits)

    @session_operation
    def select_scenes(self, sandbox, file_path, source_ids):
        from app.sandbox.batch_edit import apply_selection
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return EditResult(error=str(exc))
        return apply_selection(self, file_path, source_ids)

    async def awrite(self, file_path, content):
        return await _run_file_tool(self.write, file_path, content)

    async def aedit(self, file_path, old_string, new_string, replace_all=False):
        return await _run_file_tool(self.edit, file_path, old_string, new_string, replace_all)

    @session_operation
    def delete(self, sandbox, file_path):
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return DeleteResult(error=str(exc))
        return super().delete(file_path)


def _workspace_path(path):
    p = PurePosixPath(path)
    if not p.is_absolute() or ".." in p.parts or not p.is_relative_to("/workspace") or str(p) == "/workspace":
        raise ValueError("Work files must be inside /workspace")


SANDBOX_PROMPT = """
主 Agent 的 execute、工作文件操作在独立 AGS 沙箱运行，默认工作目录 /workspace。
同一轮中同一工作文件的多次 edit_file 会按顺序合并，任一项匹配失败则整批不写入。不要混用同一路径的创建、编辑或删除。不同文件可以并行。
同一文件需改多处时，合并成一次编辑或等上次返回后再改。遇到 parallel file mutations 错误时，
先用 read_file 核对当前内容，只补未生效的修改，禁止原样重发整批操作。
需要跨 Run 或实例重建保留的脚本、输入和输出必须写到 /workspace；该目录挂载 Session 专属 COS。
在 /workspace 复制文件时只复制内容（如 shutil.copyfile），不复制权限或时间戳；
本挂载已出现 chmod 不支持的错误，shutil.copy/copy2 可能在内容写入后仍报失败。
用 execute 执行 Python（如 python /workspace/task.py）和 /skills 下的独立脚本；
每条 execute 使用新的 Shell 进程，内存变量和 shell 环境不会自动跨调用保留。
execute 的 timeout 不能突破服务器设置的执行上限；网络下载应设置更短的连接及总超时
（如 curl --fail --location --connect-timeout 5 --max-time 30），避免长时间阻塞。
/skills 为当前会话选中的只读技能；/state 是框架虚拟文件路径，只能通过文件工具读取，Shell 无法访问。
已注册的 MCP、搜索和生图接口仍由服务器调用。
脚本生成的文件先写入 /workspace，再用 publish_sandbox_files 交付，核对发布状态及文件名。系统自动提供下载链接和文件卡片，不得在回复中输出或拼接文件地址。
publish_sandbox_files 只交付已生成文件，不负责渲染、转换或执行脚本。
不要启动脱离当前命令的后台进程；命令失败或连接超时时，不要盲目重试有外部副作用的操作。
"""


def sandbox_prompt(*, delegation, tv_only):
    prompt = SANDBOX_PROMPT
    if not tv_only:
        prompt += "如自行使用 ReportLab 生成中文 PDF，优先用技能提供的中文 TTF，避免加载不支持的 CJK TTC；可离线使用 CID 字体 STSong-Light。\n"
    if delegation:
        prompt += """子 Agent 可读取分派描述中明确指定的 /workspace 文件，并在自己的 /workspace/subtasks/<task_id>/ 目录交付成果。
分派时写明输入文件的完整路径；目录授权需以 / 结尾，含空格的路径用反引号包围。
子 Agent 不提供 execute；渲染脚本仍由主 Agent 执行。task 返回摘要和 files 路径，先读取、检查再加工。
"""
    return prompt
