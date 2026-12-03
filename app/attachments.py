"""Import frontend-owned COS objects into the current session's private workspace.

Source download URLs are capabilities: never log or persist their query strings.
Only exact configured COS endpoints are fetched, and redirects are not followed.
"""

import base64
from contextvars import ContextVar
import hashlib
import json
import logging
import mimetypes
from pathlib import PurePosixPath
import re
import shlex
from tempfile import TemporaryFile
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import httpx
from PIL import Image

from app.errors import AppError, ErrorCode
from app.object_storage import cos_client
from app.sandbox.delivery import mounted_object_key, mounted_storage


MAX_ATTACHMENTS = 8
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 20_000_000
COS_HOST = re.compile(r"[a-z0-9][a-z0-9-]*-\d+\.cos\.[a-z0-9-]+\.myqcloud\.com")
_source_fetch = ContextVar("attachment_source_fetch", default=False)


class _SourceFetchLogFilter(logging.Filter):
    def filter(self, record):
        return not _source_fetch.get()


# HTTP client debug/info records can contain signed URLs and request targets.
# Suppress only the source-fetch context; other requests retain their logs.
for _logger_name in ("httpx", "httpcore.connection", "httpcore.http11", "httpcore.http2",
                     "httpcore.proxy", "httpcore.socks"):
    logging.getLogger(_logger_name).addFilter(_SourceFetchLogFilter())


def source_hosts(settings):
    configured = getattr(settings, "attachment_source_hosts", ())
    hosts = set(configured or (
        f"{settings.cos_bucket}.cos.{settings.cos_region}.myqcloud.com",
    ))
    if any(not COS_HOST.fullmatch(host) for host in hosts):
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件来源配置必须为 COS 标准域名")
    return hosts


def needs_import(block, settings):
    if block.get("type") == "file":
        return True
    if block.get("type") != "image":
        return False
    if block.get("source_file_id"):
        return True
    try:
        return urlsplit(block.get("url", "")).netloc in source_hosts(settings)
    except ValueError:
        return False


def stored_content(content):
    """Keep stable workspace links, without inline image bytes or source signatures."""
    result = []
    for block in content:
        item = {key: value for key, value in block.items() if not key.startswith("_")}
        url = item.get("url")
        is_source = item.get("type") == "file" or bool(item.get("source_file_id"))
        if not is_source and item.get("type") == "image":
            from app.config import get_settings
            is_source = needs_import(item, get_settings())
        if is_source and url and url.startswith(("https://", "http://")):
            try:
                parsed = urlsplit(url)
                item["url"] = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            except ValueError:
                item.pop("url", None)
        result.append(item)
    return result


def _source(block, settings):
    try:
        url = block["url"]
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc not in source_hosts(settings)
                or parsed.username or parsed.password or parsed.fragment
                or not parsed.path or parsed.path == "/" or any(ord(c) < 32 for c in url)):
            raise ValueError
        name = block.get("file_name") or PurePosixPath(unquote(parsed.path)).name
        validate_file_name(name)
        return url, name
    except (KeyError, ValueError):
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件地址或文件名无效，或来源桶未获允许") from None


def validate_file_name(name):
    if (not name or name in {".", ".."} or len(name) > 200 or len(name.encode("utf-8")) > 240
            or "/" in name or "\\" in name or any(ord(c) < 32 for c in name)):
        raise ValueError("文件名无效")


def _download(url, output, limit, expected_size):
    token = _source_fetch.set(True)
    try:
        return _download_source(url, output, limit, expected_size)
    finally:
        _source_fetch.reset(token)


def _download_source(url, output, limit, expected_size):
    digest = hashlib.sha256()
    size = 0
    # trust_env=False also prevents configured HTTP proxies from receiving signed URLs.
    with httpx.Client(timeout=httpx.Timeout(60, connect=10), follow_redirects=False, trust_env=False) as client:
        with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
            if response.status_code != 200:
                raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED,
                               "源附件无法下载，请确认签名链接有效且具有读取权限", True)
            if int(response.headers.get("content-length", "0")) > limit:
                raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件超过大小限制")
            for chunk in response.iter_bytes(64 * 1024):
                size += len(chunk)
                if size > limit:
                    raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件超过大小限制")
                digest.update(chunk)
                output.write(chunk)
    if expected_size is not None and size != expected_size:
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件大小与上传信息不一致，请重新上传")
    output.seek(0)
    return size, digest.hexdigest()


def _image_url(file, size):
    if size > MAX_IMAGE_BYTES:
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "图片超过 10 MiB 限制")
    try:
        with Image.open(file) as image:
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise ValueError
            mime = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[image.format]
            image.verify()
    except Exception:
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "图片内容无效或超过像素限制，仅支持 PNG、JPEG、WebP") from None
    file.seek(0)
    data = base64.b64encode(file.read()).decode("ascii")
    file.seek(0)
    return mime, f"data:{mime};base64,{data}"


def _missing(exc):
    return str(getattr(exc, "get_status_code", lambda: None)()) == "404"


def import_attachments(settings, manager, scope, content, skill_files=()):
    selected = [block for block in content if needs_import(block, settings)]
    if not selected:
        return content
    if len(selected) > MAX_ATTACHMENTS:
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "单次最多上传八个附件")
    if manager is None or settings.agent_backend != "deepagents" or not settings.sandbox_enabled:
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "当前服务未启用附件所需的沙箱")
    try:
        # Validate all source URLs before starting any network or storage work.
        sources = {id(block): _source(block, settings) for block in selected}
        bucket, region = mounted_storage(settings)
        client = cos_client(settings, region=region)
        row = manager.store.get(scope["user_id"], scope["thread_id"])
        storage_key = row["storage_key"] if row else scope["thread_id"]
        imported = []
        for block in content:
            if id(block) not in sources:
                imported.append(block)
                continue
            url, name = sources[id(block)]
            mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
            is_image = block["type"] == "image" or mime.startswith("image/")
            limit = min(settings.attachment_max_bytes, MAX_IMAGE_BYTES) if is_image else settings.attachment_max_bytes
            with TemporaryFile("w+b") as file:
                size, sha = _download(url, file, limit, block.get("size_bytes"))
                model_url = None
                if is_image:
                    mime, model_url = _image_url(file, size)
                path = f"/workspace/uploads/{sha}/{name}"
                key = mounted_object_key(settings, storage_key, path)
                try:
                    metadata = client.head_object(Bucket=bucket, Key=key)
                except Exception as exc:
                    if not _missing(exc):
                        raise
                    metadata = {}
                if (metadata.get("x-cos-meta-sha256") != sha
                        or int(metadata.get("Content-Length", -1)) != size):
                    client.put_object(Bucket=bucket, Key=key, Body=file, ACL="private",
                                      ContentType=mime, Metadata={"x-cos-meta-sha256": sha})
                    file.seek(0)
                # Creating the sandbox after storing the object also makes the
                # first-run mount see files that arrived before instance startup.
                with manager.operation(scope, skill_files) as sandbox:
                    check = ("import hashlib,pathlib; p=pathlib.Path(" + repr(path) + "); "
                             f"print(p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest()=={sha!r})")
                    command = "python3 -c " + shlex.quote(check)
                    result = manager.provider.run(sandbox, command, timeout=30)
                    if result.exit_code or result.stdout.strip() != "True":
                        # An already running COS mount may cache a negative lookup.
                        # Write through that same mount rather than trusting a COS PUT alone.
                        file.seek(0)
                        sandbox.files.write(path, file, user=settings.sandbox_user, request_timeout=60)
                        manager.provider.flush(sandbox)
                        result = manager.provider.run(sandbox, command, timeout=30)
                        if result.exit_code or result.stdout.strip() != "True":
                            raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件已存储，但沙箱读取校验失败", True)
                    manager.provider.flush(sandbox)
                # Confirm fallback writes have persisted, and keep all input objects private.
                metadata = client.head_object(Bucket=bucket, Key=key)
                if int(metadata["Content-Length"]) != size:
                    raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件持久化校验失败", True)
                client.put_object_acl(Bucket=bucket, Key=key, ACL="private")
                item = dict(type="image" if is_image else "file", file_name=name, mime_type=mime,
                            size_bytes=size, sha256=sha, path=path, object_key=key,
                            attachment_id="att_" + sha,
                            url=f"/v1/threads/{quote(scope['thread_id'], safe='')}/files/content?user_id={quote(scope['user_id'], safe='')}&path={quote(path, safe='')}")
                if not is_image:
                    item["url"] += "&download=true"
                if block.get("source_file_id"):
                    item["source_file_id"] = block["source_file_id"]
                if model_url:
                    item["_model_url"] = model_url
                imported.append(item)
        return imported
    except AppError:
        raise
    except Exception:
        # SDK/HTTP exception strings may contain signed source URLs or credentials.
        raise AppError(ErrorCode.ATTACHMENT_IMPORT_FAILED, "附件导入失败，请检查源链接有效期、COS 权限和沙箱状态", True) from None


def attachment_summary(block):
    return json.dumps({key: block[key] for key in ("file_name", "mime_type", "size_bytes", "path")
                       if key in block}, ensure_ascii=False)
