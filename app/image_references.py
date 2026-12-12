"""Resolve reference images without giving image providers storage credentials."""

from io import BytesIO
from pathlib import PurePosixPath
import re
import shlex
from urllib.parse import quote, unquote, urlsplit

import httpx
from PIL import Image

from app.attachments import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS
from app.image_generation import ImageGenerationError, ReferenceImage
from app.sandbox.delivery import decode_artifact, is_sandbox_artifact_url, mounted_object_key, mounted_storage


MAX_REFERENCES = 8


def _checked_image(name, data):
    if len(data) > MAX_IMAGE_BYTES:
        raise ImageGenerationError("单张参考图最多 10 MiB")
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError
            mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[image.format]
            image.verify()
        return ReferenceImage(name, mime, data)
    except Exception:
        raise ImageGenerationError("参考图内容无效，仅支持 PNG、JPEG、WebP，最多 2000 万像素") from None


def _source(settings, value):
    if not isinstance(value, str) or not value or any(ord(c) < 32 for c in value) or "\\" in value:
        raise ImageGenerationError("参考图必须是当前会话的 /workspace 路径或本工具生成的 COS 图片链接")
    if is_sandbox_artifact_url(value):
        return _artifact_source(settings, value)
    path = PurePosixPath(value)
    if value.startswith("/"):
        if (not path.is_relative_to("/workspace") or str(path) == "/workspace"
                or ".." in path.parts or str(path) != value):
            raise ImageGenerationError("参考图路径必须位于当前会话的 /workspace 内")
        return "workspace", value, path.name
    parsed = urlsplit(value)
    prefix = quote(settings.image_upload_prefix.strip("/"), safe="/")
    prefix = "/" + prefix + "/" if prefix else "/"
    pattern = re.escape(prefix) + r"img_[0-9a-f]{32}/generated-[0-9]+\.(?:png|jpe?g|webp)"
    if (parsed.scheme != "https" or parsed.netloc != f"{settings.cos_bucket}.cos.{settings.cos_region}.myqcloud.com"
            or parsed.query or parsed.fragment or not re.fullmatch(pattern, parsed.path)):
        raise ImageGenerationError("参考图链接仅支持本工具生成的 COS 图片；用户上传图片请使用其 /workspace 路径")
    return "generated", value, PurePosixPath(parsed.path).name


def _artifact_source(settings, value):
    from app.runtime import runtime
    from app.sandbox.backend import execution_scope

    try:
        descriptor = decode_artifact(settings, value.split("/")[-2])
        scope = execution_scope()
        if (descriptor["user_id"] != scope["user_id"] or descriptor["thread_id"] != scope["thread_id"]
                or descriptor["mime_type"] not in {"image/png", "image/jpeg", "image/webp"}
                or descriptor["file_name"] != unquote(value.split("/")[-1])):
            raise ValueError
        manager = runtime.get_sandbox_manager()
        row = manager.store.get(scope["user_id"], scope["thread_id"])
        bucket, region = mounted_storage(settings)
        if (descriptor["bucket"], descriptor["region"]) != (bucket, region):
            raise ValueError
        prefix = mounted_object_key(settings, row["storage_key"], "/workspace/.reference").rsplit("/", 1)[0] + "/"
        if not descriptor["key"].startswith(prefix):
            raise ValueError
        return _source(settings, "/workspace/" + descriptor["key"][len(prefix):])
    except Exception:
        raise ImageGenerationError("参考图链接必须属于当前会话，请使用工具返回的 /workspace 路径") from None


def _read_workspace(settings, path, *, max_bytes=MAX_IMAGE_BYTES, label="参考图"):
    from langgraph.config import get_config
    from app.sandbox.backend import execution_scope, selected_skills_backend
    from app.runtime import runtime

    # Child tasks lack the main agent's sandbox_scope; they must not gain
    # unrestricted access by guessing another task's material path.
    try:
        scope = execution_scope()
    except Exception:
        raise ImageGenerationError("读取会话参考图需要主 Agent 的沙箱上下文，请由主 Agent 执行参考图生图") from None
    manager = runtime.get_sandbox_manager()
    if manager is None:
        raise ImageGenerationError("参考图读取需要启用当前会话沙箱")
    active_skills = get_config().get("configurable", {}).get("subagent_scope", {}).get("active_skill_ids", [])
    _, skill_files = selected_skills_backend(settings, tuple(active_skills))
    try:
        data = None
        with manager.operation(scope, skill_files) as sandbox:
            program = ("import pathlib; p=pathlib.Path(" + repr(path) + "); "
                       f"assert p.resolve()==p and p.is_file() and p.stat().st_size<={max_bytes}")
            result = manager.provider.run(sandbox, "python3 -c " + shlex.quote(program), timeout=30)
            if not result.exit_code:
                data = bytes(sandbox.files.read(path, format="bytes", user=settings.sandbox_user, request_timeout=30))
        if data is None or len(data) > max_bytes:
            raise ImageGenerationError(f"{label}不存在、超过大小限制或包含符号链接")
        return data
    except ImageGenerationError:
        raise
    except Exception:
        raise ImageGenerationError("当前会话的参考图读取失败") from None


def _read_generated(url):
    content = bytearray()
    try:
        with httpx.Client(timeout=30, trust_env=False, follow_redirects=False) as client:
            with client.stream("GET", url) as response:
                if response.status_code != 200:
                    raise ImageGenerationError("参考图无法下载，请重新上传到当前会话")
                if int(response.headers.get("content-length", "0")) > MAX_IMAGE_BYTES:
                    raise ImageGenerationError("单张参考图最多 10 MiB")
                for chunk in response.iter_bytes(64 * 1024):
                    content.extend(chunk)
                    if len(content) > MAX_IMAGE_BYTES:
                        raise ImageGenerationError("单张参考图最多 10 MiB")
        return bytes(content)
    except ImageGenerationError:
        raise
    except Exception:
        raise ImageGenerationError("参考图下载失败") from None


def load_reference_images(settings, values, *, max_references=MAX_REFERENCES):
    if not isinstance(values, list) or not values:
        raise ImageGenerationError("至少需要一张参考图")
    if max_references is not None and len(values) > max_references:
        raise ImageGenerationError(f"参考图数量必须为 1 到 {max_references} 张")
    sources = [_source(settings, value) for value in values]
    return [_checked_image(name, _read_workspace(settings, value) if kind == "workspace" else _read_generated(value))
            for kind, value, name in sources]
