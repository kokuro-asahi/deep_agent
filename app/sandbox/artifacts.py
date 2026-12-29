"""Deliver sandbox files to the existing artifact pipeline, without rendering."""

import json
import mimetypes
import re
from pathlib import PurePosixPath
import shlex
import time
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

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


class ManifestValidationError(AppError):
    """An agent-authored manifest can be corrected without restarting the run."""

    def __init__(self, detail: str):
        super().__init__(
            ErrorCode.TOOL_CALL_FAILED,
            "交付清单格式错误：" + detail + "。"
            "请修改清单后再次调用 publish_sandbox_files，复用已生成文件，无需重新生成。"
            "顶层仅允许 version 和 files；预览字段必须放在 files[] 的文件项中；"
            "不支持 name/file_name，文件名取 path 的文件名部分。普通 PDF 自动提供预览，"
            '最小示例：{"version":1,"files":[{"path":"/workspace/result.pdf"}]}。',
            retryable=True,
        )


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
        try:
            manifest = SandboxManifest.model_validate_json(bytes(content))
        except ValidationError as exc:
            # Keep input values and parser context out of model-facing errors.
            issues = exc.errors(include_url=False, include_context=False, include_input=False)
            detail = "; ".join(
                f"{'.'.join(map(str, issue['loc'])) or 'JSON'}: "
                + ("不支持此字段" if issue["type"] == "extra_forbidden" else issue["msg"])
                for issue in issues[:8]
            )
            # AppError passes through SandboxManager.operation unchanged.
            raise ManifestValidationError(detail) from exc
        for index, file in enumerate(manifest.files):
            for field in ("path", "preview_path"):
                path = getattr(file, field)
                if path is not None:
                    try:
                        _workspace_path(path)
                    except ValueError as exc:
                        raise ManifestValidationError(f"files[{index}].{field}: {exc}") from exc
            if file.preview_path and (PurePosixPath(file.path).suffix.lower() != ".pptx"
                                      or PurePosixPath(file.preview_path).suffix.lower() != ".pdf"):
                raise ManifestValidationError(f"files[{index}].preview_path 仅用于 PPTX 的 PDF 预览")
        return manifest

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
        # Older evaluation prompts still produce report-v001.md/pdf. Keep the
        # storage key intact and use the localized name for both signed links.
        source = PurePosixPath(path)
        name = source.name
        if (path.startswith(("/workspace/script-evaluation/", "/workspace/nicholl/"))
                and source.suffix.lower() in {".md", ".pdf"}):
            name = re.sub(r"(?<![a-z])report(?![a-z])", "报告", name, flags=re.IGNORECASE | re.ASCII)
        mime_type = "application/pdf" if preview else (mimetypes.guess_type(name)[0] or "application/octet-stream")
        url = artifact_url(self.settings, scope, bucket=bucket, region=region, key=key, name=name,
                           mime_type=mime_type, size=info["size"], etag=etag, preview=preview)
        return dict(url=url, mime_type=mime_type, file_name=name, size_bytes=info["size"])

    def publish(self, scope, manifest_path: str):
        try:
            _workspace_path(manifest_path)
        except ValueError as exc:
            raise ManifestValidationError(f"manifest_path: {exc}") from exc
        try:
            _, region = mounted_storage(self.settings)
            # Fail clearly before using a sandbox if the template mapping is absent.
            mounted_object_key(self.settings, "configuration-check", manifest_path)
            with self.manager.operation(scope, self.skill_files) as sandbox:
                manifest = self._manifest(sandbox, manifest_path)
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
                    is_pdf = original["mime_type"] == "application/pdf"
                    if is_pdf or file.preview_status == "ready":
                        preview = {"preview_status": "unavailable"}
                        preview_path = file.path if is_pdf else file.preview_path
                        if preview_path:
                            try:
                                pdf = self._link(client, scope, row["storage_key"], sandbox, preview_path,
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

    from langchain_core.tools import tool

    @tool(response_format="content_and_artifact")
    def publish_sandbox_files(manifest_path: str):
        """交付当前会话沙箱中已生成的文件，返回交付状态、文件 ID 和文件名。系统自动展示下载链接和文件卡片，回复只说明成果，禁止输出文件地址。

        manifest_path 必须是 /workspace 下已保存的 JSON 清单文件路径，清单最大 64KiB。
        顶层仅允许 version（固定为 1）和 files（1–8 个文件项），禁止额外字段。
        每个 files[] 文件项必须包含 path；path 使用 /workspace 下的文件绝对路径，最多 1024 字符。
        文件名取 path 的文件名部分，不支持 name 或 file_name；剧本评估目录下 Markdown 和 PDF 文件名中的独立单词 report 自动显示为“报告”。

        普通 PDF 自动提供预览，不填 preview_status 或 preview_path，最小清单为
        {"version":1,"files":[{"path":"/workspace/result.pdf"}]}。

        PPTX 的独立 PDF 预览必须写在同一个 files[] 文件项内，例如
        {"version":1,"files":[{"path":"/workspace/result.pptx",
        "preview_status":"ready","preview_path":"/workspace/preview.pdf"}]}。
        preview_status 仅允许 ready、unavailable、disabled，默认 disabled；
        preview_path 仅用于 PPTX 的 PDF 预览，使用最多 1024 字符的 /workspace 绝对路径，预览最大 50MiB。
        文件项还可包含 slide_count（1–50）、theme（最多 40 字符）、theme_name（最多 80 字符）；
        这些字段和预览字段都不能放在顶层，文件项也禁止额外字段。

        清单格式报错后修改清单，再调用本工具；复用已生成文件，无需重新生成。
        仅负责文件交付，不执行脚本或生成文件。先等待 execute 完成再调用；最多八个文件，单文件最大100MiB。
        """
        delivery = publisher.publish(execution_scope(), manifest_path)
        # Keep signed URLs in ToolMessage.artifact, outside the provider payload.
        receipt = {"status": delivery["status"], "files": [
            {"id": item["id"], "file_name": item["file_name"]} for item in delivery["files"]
        ]}
        return receipt, delivery

    return publish_sandbox_files
