"""Deliver sandbox files to the existing artifact pipeline, without rendering."""

import json
import mimetypes
from pathlib import PurePosixPath
import shlex
import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.errors import AppError, ErrorCode
from app.object_storage import cos_client
from app.sandbox.delivery import artifact_url, mounted_object_key, mounted_storage
from app.sandbox.backend import _workspace_path, execution_scope


MAX_FILE_BYTES = 100 * 1024 * 1024
MAX_PREVIEW_BYTES = 50 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024


class SandboxFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=1024)
    preview_path: str | None = Field(default=None, max_length=1024)
    preview_status: Literal["ready", "unavailable", "disabled"] = "disabled"
    slide_count: int | None = Field(default=None, ge=1, le=50)
    theme: str | None = Field(default=None, max_length=40)
    theme_name: str | None = Field(default=None, max_length=80)


class SandboxManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Literal[1]
    files: list[SandboxFile] = Field(min_length=1, max_length=8)


class SandboxFilePublisher:
    def __init__(self, manager, skill_files=()):
        self.manager = manager
        self.settings = manager.settings
        self.skill_files = skill_files

    def _inspect(self, sandbox, source: str, limit: int):
        _workspace_path(source)
        # Resolve links inside the sandbox, never against the host filesystem.
        # Only metadata and the first five bytes cross the sandbox API here.
        program = (
            "import json,pathlib; "
            f"p=pathlib.Path({source!r}).resolve(strict=True); "
            "assert p.is_relative_to('/workspace') and p.is_file(), 'Not a workspace file'; "
            "f=p.open('rb'); head=f.read(5).hex(); f.close(); "
            "print(json.dumps({'path':str(p),'size':p.stat().st_size,'head':head}))"
        )
        result = self.manager.provider.run(sandbox, "python3 -c " + shlex.quote(program), timeout=20)
        if result.exit_code:
            raise ValueError("沙箱工作文件不存在或路径无效")
        info = json.loads(result.stdout)
        _workspace_path(info["path"])
        if not 0 <= info["size"] <= limit:
            raise ValueError("沙箱文件超过交付大小限制")
        return info

    def _manifest(self, sandbox, path):
        info = self._inspect(sandbox, path, MAX_MANIFEST_BYTES)
        chunks = sandbox.files.read(info["path"], format="stream", user=self.settings.sandbox_user,
                                    request_timeout=30)
        content = bytearray()
        try:
            for chunk in chunks:
                content.extend(chunk)
                if len(content) > MAX_MANIFEST_BYTES:
                    raise ValueError("交付清单过大")
        finally:
            close = getattr(chunks, "close", None)
            if close:
                close()
        if len(content) != info["size"]:
            raise ValueError("交付清单在读取期间发生变化")
        return SandboxManifest.model_validate_json(bytes(content))

    def _object(self, client, bucket, key, info):
        # A filesystem sync may precede object visibility; bounded HEAD retries
        # verify the mapping and size without downloading the generated file.
        for attempt in range(3):
            try:
                metadata = client.head_object(Bucket=bucket, Key=key)
            except Exception as exc:
                status = getattr(exc, "get_status_code", lambda: None)()
                if str(status) != "404":
                    raise
            else:
                if int(metadata["Content-Length"]) == info["size"]:
                    return metadata["ETag"]
            if attempt < 2:
                time.sleep(0.2 * (attempt + 1))
        raise ValueError("COS 文件尚未同步或路径映射不匹配，请检查 SANDBOX_COS_PATH 后重新交付")

    def _link(self, client, scope, storage_key, sandbox, path, limit, *, preview=False):
        info = self._inspect(sandbox, path, limit)
        head = bytes.fromhex(info["head"])
        if preview and not head.startswith(b"%PDF-"):
            raise ValueError("预览不是有效的 PDF")
        if PurePosixPath(path).suffix.lower() == ".pptx" and not head.startswith(b"PK\x03\x04"):
            raise ValueError("PPTX 文件内容无效")
        key = mounted_object_key(self.settings, storage_key, info["path"])
        bucket, region = mounted_storage(self.settings)
        etag = self._object(client, bucket, key, info)
        name = PurePosixPath(path).name
        mime_type = "application/pdf" if preview else (mimetypes.guess_type(name)[0] or "application/octet-stream")
        url = artifact_url(self.settings, scope, bucket=bucket, region=region, key=key, name=name,
                           mime_type=mime_type, size=info["size"], etag=etag, preview=preview)
        return dict(url=url, mime_type=mime_type, file_name=name, size_bytes=info["size"])

    def publish(self, scope, manifest_path: str):
        _workspace_path(manifest_path)
        try:
            _, region = mounted_storage(self.settings)
            # Fail clearly before using a sandbox if the template mapping is absent.
            mounted_object_key(self.settings, "configuration-check", manifest_path)
            with self.manager.operation(scope, self.skill_files) as sandbox:
                manifest = self._manifest(sandbox, manifest_path)
                for file in manifest.files:
                    _workspace_path(file.path)
                    if file.preview_path:
                        _workspace_path(file.preview_path)
                        if (PurePosixPath(file.path).suffix.lower() != ".pptx"
                                or PurePosixPath(file.preview_path).suffix.lower() != ".pdf"):
                            raise ValueError("PPT 预览文件必须为 PDF")
                row = self.manager.store.get(scope["user_id"], scope["thread_id"])
                if not row or not row.get("storage_key"):
                    raise ValueError("未找到当前会话的 COS 存储映射")
                self.manager.provider.flush(sandbox)
                client = cos_client(self.settings, region=region)
                published = []
                for file in manifest.files:
                    is_ppt = PurePosixPath(file.path).suffix.lower() == ".pptx"
                    original = self._link(client, scope, row["storage_key"], sandbox, file.path, MAX_FILE_BYTES)
                    preview = {"preview_status": file.preview_status}
                    if file.preview_status == "ready":
                        preview = {"preview_status": "unavailable"}
                        if file.preview_path:
                            try:
                                pdf = self._link(client, scope, row["storage_key"], sandbox, file.preview_path,
                                                 MAX_PREVIEW_BYTES, preview=True)
                                preview = dict(preview_status="ready", preview_url=pdf["url"],
                                               preview_mime_type="application/pdf")
                            except Exception:
                                # The original remains deliverable if its preview failed.
                                pass
                    published.append(dict(id=("ppt_" if is_ppt else "file_") + uuid4().hex,
                                          **original, slide_count=file.slide_count, theme=file.theme,
                                          theme_name=file.theme_name, **preview))
            return {"status": "succeeded", "request_id": "delivery_" + uuid4().hex, "files": published}
        except AppError:
            raise
        except ValueError as exc:
            raise AppError(ErrorCode.TOOL_CALL_FAILED, str(exc)) from exc
        except Exception as exc:
            raise AppError(ErrorCode.TOOL_CALL_FAILED, "沙箱文件交付失败，请检查 COS 挂载映射和读取权限", True) from exc


def make_publish_sandbox_files(manager, skill_files=()):
    publisher = SandboxFilePublisher(manager, skill_files)

    def publish_sandbox_files(manifest_path: str) -> dict:
        """交付当前会话沙箱中已生成的文件，返回真实下载链接及前端文件卡片。

        manifest_path 必须是 /workspace 下的 JSON 文件，格式为
        {"version":1,"files":[{"path":"/workspace/result.pptx"}]}。
        可选 preview_status=ready 和 preview_path（PDF），以及 slide_count、theme、theme_name。
        仅负责文件交付，不执行脚本或生成文件。先等待 execute 完成再调用；最多八个文件，单文件最大100MiB。
        """
        return publisher.publish(execution_scope(), manifest_path)

    return publish_sandbox_files
