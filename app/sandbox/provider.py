"""The E2B-compatible AGS transport. No credentials enter agent tool arguments."""

import io
import logging
import re
import shlex
import zipfile
from uuid import uuid4

from app.errors import AppError, ErrorCode


logger = logging.getLogger(__name__)


def _skill_archive(skill_files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in skill_files:
            relative = path.removeprefix("/skills/")
            if (relative == path or "\\" in relative or "\x00" in relative
                    or any(part in {"", ".", ".."} for part in relative.split("/"))):
                raise ValueError("Invalid sandbox skill path")
            archive.writestr(relative, content)
        if not archive.filelist:
            return None
    return buffer.getvalue()


class SandboxMissing(Exception):
    """A control-plane lookup explicitly established that the instance is gone."""


class TencentProvider:
    def __init__(self, settings):
        self.settings = settings

    def validate(self):
        s = self.settings
        if not s.sandbox_api_key or not s.sandbox_template or not s.sandbox_cos_mount:
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE,
                           "请配置 E2B_API_KEY、SANDBOX_TEMPLATE 和 SANDBOX_COS_MOUNT")
        if not 120 <= s.sandbox_ttl_seconds <= 86400:
            raise ValueError("SANDBOX_TTL_SECONDS 必须在 120–86400 秒之间")
        if s.sandbox_command_timeout_seconds <= 0 or s.sandbox_user not in {"user", "root"}:
            raise ValueError("沙箱命令超时必须为正数，SANDBOX_USER 必须为 user 或 root")
        domain = s.sandbox_domain
        if not domain or any(char in domain for char in "/:@ \t\n"):
            raise ValueError("E2B_DOMAIN 必须为域名，不包含协议、端口或路径")

    def options(self):
        return {"api_key": self.settings.sandbox_api_key, "domain": self.settings.sandbox_domain,
                "request_timeout": 30}

    def create(self, storage_key):
        from e2b import Sandbox

        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", storage_key):
            raise ValueError("thread_id 不是有效的 AGS 存储复用键")
        # The tool's VolumeTemplate mount resolves ReuseKey from metadata.
        # Do not override it with legacy x-mounts/StorageSource options.
        return Sandbox.create(template=self.settings.sandbox_template,
                              timeout=self.settings.sandbox_ttl_seconds,
                              metadata={"thread_id": storage_key}, **self.options())

    def connect(self, sandbox_id):
        from e2b import Sandbox
        from e2b.connection_config import ConnectionConfig
        from packaging.version import Version

        # SDK 2.5 Sandbox.connect first renews and auto-resumes on any SDK error.
        # This service only reattaches to running instances; never auto-resume.
        info = self.info(sandbox_id)
        if info.state != "running":
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "沙箱尚未运行，请检查实例状态")
        token = info._envd_access_token
        headers = {"X-Access-Token": token} if isinstance(token, str) and token else {}
        return Sandbox(sandbox_id=sandbox_id, sandbox_domain=info.sandbox_domain,
                       envd_version=Version(info.envd_version), envd_access_token=token,
                       connection_config=ConnectionConfig(extra_sandbox_headers=headers, **self.options()))

    @staticmethod
    def _check_control(response):
        from e2b.api import handle_api_exception

        # SDK 2.5 uses generic SandboxException even for HTTP 404. Inspect the
        # actual control-plane status, never infer disappearance from error text.
        if response.status_code == 404:
            raise SandboxMissing()
        if response.status_code >= 300:
            raise handle_api_exception(response)

    def _api_client(self):
        from e2b.api import ApiClient
        from e2b.connection_config import ConnectionConfig
        from e2b.sandbox.main import SandboxBase

        return ApiClient(ConnectionConfig(**self.options()), limits=SandboxBase._limits)

    def info(self, sandbox_id):
        from e2b.api.client.api.sandboxes import get_sandboxes_sandbox_id
        from e2b.sandbox.sandbox_api import SandboxInfo

        with self._api_client() as client:
            response = get_sandboxes_sandbox_id.sync_detailed(sandbox_id, client=client)
        self._check_control(response)
        return SandboxInfo._from_sandbox_detail(response.parsed)

    def renew(self, sandbox_id):
        from e2b.api.client.api.sandboxes import post_sandboxes_sandbox_id_timeout
        from e2b.api.client.models import PostSandboxesSandboxIDTimeoutBody

        with self._api_client() as client:
            response = post_sandboxes_sandbox_id_timeout.sync_detailed(
                sandbox_id, client=client,
                body=PostSandboxesSandboxIDTimeoutBody(timeout=self.settings.sandbox_ttl_seconds))
        self._check_control(response)

    def kill(self, sandbox_id):
        from e2b import Sandbox

        Sandbox.kill(sandbox_id, **self.options())
        try:
            # Do not reuse the COS directory while an old instance can write.
            self.info(sandbox_id)
        except SandboxMissing:
            return
        raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "旧沙箱尚未确认销毁，请稍后重试", True)

    def initialize(self, sandbox, skill_files):
        # Check before any write so a missing template mount cannot appear to
        # be persistent storage.
        result = self.run(sandbox, "mountpoint -q /workspace && test -w /workspace", timeout=30, cwd="/")
        if result.exit_code != 0:
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE,
                           "沙箱 /workspace 未正确挂载或不可写，请检查 COS 挂载和执行用户权限")
        root_result = self.run(sandbox, "mkdir -p /skills && chmod 755 /skills", timeout=30, user="root", cwd="/")
        if root_result.exit_code != 0:
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "沙箱技能目录初始化失败")
        archive = _skill_archive(skill_files)
        command = "chmod -R a-w /skills && sync"
        if archive is not None:
            # Keep the temporary package outside the persistent workspace.
            package = f"/root/skills-{uuid4().hex}.zip"
            sandbox.files.write(package, archive, user="root", request_timeout=30)
            command = (f"trap 'unlink {package}' EXIT; "
                       f"umask 022 && python3 -m zipfile -e {package} /skills && {command}")
        result = self.run(sandbox, command, timeout=30, user="root", cwd="/")
        if result.exit_code != 0:
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "沙箱技能初始化失败")

    def run(self, sandbox, command, *, timeout, cwd="/workspace", user=None):
        from e2b import CommandExitException, TimeoutException

        # envd's connection timeout alone need not kill the process. GNU timeout
        # bounds the process group, including descendants, inside the sandbox.
        wrapped = f"timeout --signal=TERM --kill-after=5 {int(timeout)}s bash -c {shlex.quote(command)}"
        try:
            return sandbox.commands.run(wrapped, user=user or self.settings.sandbox_user, cwd=cwd,
                                        envs={"SUBAGENT_CONCURRENCY": str(getattr(self.settings, "subagent_concurrency", 4))},
                                        timeout=timeout + 15, request_timeout=30)
        except CommandExitException as exc:
            return exc
        except TimeoutException as exc:
            logger.exception("Sandbox command result timed out (command limit: %s seconds)", timeout)
            # A lost result does not prove that remote writes have stopped.
            # End the Run and let its normal cleanup reconcile live processes;
            # never turn an ambiguous timeout into a successful tool response.
            raise AppError(
                ErrorCode.TOOL_CALL_FAILED,
                f"沙箱命令等待结果超时（本次执行上限 {timeout:g} 秒）；"
                "命令未自动重试，远端执行状态需核对。请检查下载或外部请求，"
                "为其设置短于执行上限的连接及总超时。",
                False,
            ) from exc

    def flush(self, sandbox):
        result = self.run(sandbox, "sync", timeout=30)
        if result.exit_code:
            raise AppError(ErrorCode.SANDBOX_UNAVAILABLE, "沙箱文件同步失败，工作文件持久化状态待确认", True)
