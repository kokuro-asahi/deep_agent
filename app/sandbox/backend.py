"""DeepAgents 0.7.35 protocol adapter and selected, read-only skills view."""

from functools import wraps
import asyncio
import json
from pathlib import Path, PurePosixPath
import shlex

from deepagents.backends.composite import CompositeBackend
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.backends.protocol import (
    BackendProtocol, DeleteResult, EditResult, ExecuteResponse, FileDownloadResponse,
    FileUploadResponse, GlobResult, GrepResult, LsResult, ReadResult, WriteResult,
)
from deepagents.backends.sandbox import BaseSandbox
from langgraph.config import get_config

from app.errors import AppError, ErrorCode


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


def selected_skills_backend(settings, active_skill_ids):
    from app.skills import SkillRegistry
    from app.skill_tools import SkillToolRegistry

    root = Path(settings.agent_filesystem_root).expanduser().resolve()
    definitions = {skill.id: skill for skill in SkillRegistry(settings).list()}
    routes, files = {}, []
    total = 0
    max_bytes = getattr(settings, "sandbox_skills_max_bytes", 64 * 1024 * 1024)
    for skill_id in active_skill_ids:
        if PurePosixPath(skill_id).name != skill_id or skill_id in {".", "..", ""}:
            raise ValueError("Skill name must be a safe directory name")
        if skill_id not in definitions:
            raise ValueError(f"Unknown active skill id: {skill_id}")
        definition = definitions[skill_id]
        source = (root / definition.path.strip("/")).resolve()
        source.relative_to(root)
        routes[f"/{skill_id}/"] = ReadOnlySkillBackend(root_dir=source)
        for path in sorted(source.rglob("*")):
            if path.is_symlink():
                raise ValueError("Sandbox skill packages cannot contain symbolic links")
            if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".pyc":
                continue
            total += path.stat().st_size
            if total > max_bytes:
                raise ValueError(
                    f"Selected skill packages exceed SANDBOX_SKILLS_MAX_BYTES ({max_bytes} bytes)"
                )
            content = path.read_bytes()
            files.append((f"/skills/{skill_id}/{path.relative_to(source).as_posix()}", content))
        for relative, content in SkillToolRegistry(settings).runtime_files_for(definition).items():
            path = PurePosixPath(relative)
            if (path.is_absolute() or '..' in path.parts or str(path) != relative
                    or not path.parts or '\\' in relative or not isinstance(content, bytes)):
                raise ValueError("Runtime skill files must use safe relative paths and bytes")
            target = f"/skills/{skill_id}/{relative}"
            if any(name == target for name, _ in files):
                raise ValueError(f"Runtime skill file conflicts with a packaged file: {relative}")
            total += len(content)
            if total > max_bytes:
                raise ValueError(f"Selected skill packages exceed SANDBOX_SKILLS_MAX_BYTES ({max_bytes} bytes)")
            files.append((target, content))
    return CompositeBackend(default=EmptySkillsBackend(), routes=routes), tuple(files)


def session_operation(method):
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self.manager.operation(execution_scope(), self.skill_files) as sandbox:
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

    # BaseSandbox file helpers consist of several execute/upload round trips.
    # Keep the entire operation serialized, not only the individual primitives.
    @session_operation
    def write(self, sandbox, file_path, content):
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return WriteResult(error=str(exc))
        return super().write(file_path, content)

    @session_operation
    def edit(self, sandbox, file_path, old_string, new_string, replace_all=False):
        try:
            _workspace_path(file_path)
        except ValueError as exc:
            return EditResult(error=str(exc))
        return super().edit(file_path, old_string, new_string, replace_all)

    async def awrite(self, file_path, content):
        return await asyncio.to_thread(self.write, file_path, content)

    async def aedit(self, file_path, old_string, new_string, replace_all=False):
        return await asyncio.to_thread(self.edit, file_path, old_string, new_string, replace_all)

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
需要跨 Run 或实例重建保留的脚本、输入和输出必须写到 /workspace；该目录挂载 Session 专属 COS。
在 /workspace 复制文件时只复制内容（如 shutil.copyfile），不复制权限或时间戳；
本挂载已出现 chmod 不支持的错误，shutil.copy/copy2 可能在内容写入后仍报失败。
用 execute 执行 Python（如 python /workspace/task.py）和 /skills 下的独立脚本；
每条 execute 使用新的 Shell 进程，内存变量和 shell 环境不会自动跨调用保留。
execute 的 timeout 不能突破服务器设置的执行上限；网络下载应设置更短的连接及总超时
（如 curl --fail --location --connect-timeout 5 --max-time 30），避免长时间阻塞。
用 ReportLab 生成中文 PDF 时，优先使用当前技能自带的中文 TrueType 字体。
系统 /usr/share/fonts/opentype/noto/*CJK*.ttc 含 PostScript 轮廓，ReportLab TTFont 不支持，
不要直接注册，也不要为修复此错误临时从 GitHub 下载大字体。
无可用中文 TrueType 字体时，可离线使用内置 CID 字体：
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
将 ParagraphStyle、表格、页眉页脚等中文文本的 fontName 设为 STSong-Light，段落设置 wordWrap="CJK"。
该 CID 方案依赖阅读器提供中文字体；需要嵌入字体时使用技能内已验证的中文 TTF。
/skills 为当前会话选中的只读技能；/state 是框架虚拟文件路径，只能通过文件工具读取，Shell 无法访问。
PPT 等独立 Skill 脚本通过 execute 在沙箱运行；已注册的 MCP、搜索和生图接口仍由服务器调用。
脚本生成的文件先写入 /workspace，再用 publish_sandbox_files 交付，获得下载卡片和真实链接。
publish_sandbox_files 只交付已生成文件，不负责渲染、转换或执行脚本。
子 Agent 可读取分派描述中明确指定的 /workspace 文件，并在自己的 /workspace/subtasks/<task_id>/ 目录交付成果。
分派时写明输入文件的完整路径；目录授权需以 / 结尾，含空格的路径用反引号包围。
子 Agent 不提供 execute；PPT 渲染等脚本仍由主 Agent 执行。task 返回摘要和 files 路径，先读取、检查再加工。
不要启动脱离当前命令的后台进程；命令失败或连接超时时，不要盲目重试有外部副作用的操作。
"""
