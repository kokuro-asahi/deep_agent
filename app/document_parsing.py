"""Parse owned PDFs before model execution; cache Tencent tasks and private outputs.

Runs in the existing background Run, including for externally uploaded attachments.
Provider signatures and temporary result URLs never enter messages or job records.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
import shlex
import stat
from tempfile import TemporaryFile
import time
from urllib.parse import urlsplit
from zipfile import BadZipFile, ZipFile

import httpx

from app.attachments import COS_HOST, _source_fetch
from app.errors import AppError, ErrorCode
from app.object_storage import cos_client
from app.sandbox.delivery import mounted_object_key, mounted_storage


PARSER_VERSION = "tencent-multimodal-v1"
MAX_ZIP_BYTES = 128 * 1024 * 1024
MAX_OUTPUT_BYTES = 256 * 1024 * 1024
MAX_OUTPUT_FILES = 4096


def is_pdf(block):
    return block.get("type") == "file" and (
        block.get("mime_type") == "application/pdf"
        or PurePosixPath(block.get("file_name", "")).suffix.lower() == ".pdf")


def parsing_enabled(settings):
    return getattr(settings, "pdf_parsing_enabled", True)


def parse_error(message, retryable=False):
    return AppError(ErrorCode.DOCUMENT_PARSE_FAILED, message, retryable)


@contextmanager
def _private_http():
    # Reuse attachment HTTP log suppression for signed result URLs/credentials.
    token = _source_fetch.set(True)
    try:
        yield
    finally:
        _source_fetch.reset(token)


class TencentAPIError(AppError):
    pass


class TencentDocumentClient:
    """Tencent API 3.0 TC3 signing over the exact UTF-8 request body."""

    def __init__(self, settings):
        self.settings = settings
        self.secret_id = settings.pdf_parsing_secret_id
        self.secret_key = settings.pdf_parsing_secret_key
        if not self.secret_id or not self.secret_key:
            raise parse_error("PDF 解析缺少腾讯云凭证，请配置 PDF_PARSING_SECRET_ID / SECRET_KEY 或 COS 凭证")

    def call(self, action, params):
        payload = json.dumps(params, ensure_ascii=False, separators=(",", ":")).encode()
        timestamp = int(time.time())
        date = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")
        scope = f"{date}/ocr/tc3_request"
        content_type = "application/json; charset=utf-8"
        headers = {"Content-Type": content_type, "Host": "ocr.tencentcloudapi.com",
                   "X-TC-Action": action, "X-TC-Version": "2018-11-19",
                   "X-TC-Timestamp": str(timestamp), "X-TC-Region": self.settings.pdf_parsing_region}
        canonical = (f"POST\n/\n\ncontent-type:{content_type}\nhost:ocr.tencentcloudapi.com\n"
                     f"x-tc-action:{action.lower()}\n\ncontent-type;host;x-tc-action\n"
                     + hashlib.sha256(payload).hexdigest())
        signing = ("TC3" + self.secret_key).encode()
        for value in (date, "ocr", "tc3_request"):
            signing = hmac.new(signing, value.encode(), hashlib.sha256).digest()
        to_sign = f"TC3-HMAC-SHA256\n{timestamp}\n{scope}\n" + hashlib.sha256(canonical.encode()).hexdigest()
        signature = hmac.new(signing, to_sign.encode(), hashlib.sha256).hexdigest()
        headers["Authorization"] = (f"TC3-HMAC-SHA256 Credential={self.secret_id}/{scope}, "
                                    f"SignedHeaders=content-type;host;x-tc-action, Signature={signature}")
        with _private_http(), httpx.Client(timeout=60, trust_env=False, follow_redirects=False) as client:
            response = client.post("https://ocr.tencentcloudapi.com/", headers=headers, content=payload)
            response.raise_for_status()
            result = response.json()["Response"]
        if "Error" in result:
            # Provider messages can contain input URLs. Only expose a safe error code.
            code = str(result["Error"].get("Code", "Unknown"))
            if not re.fullmatch(r"[A-Za-z0-9_.]{1,128}", code):
                code = "Unknown"
            retryable = code.startswith(("InternalError", "RequestLimitExceeded", "FailedOperation"))
            if code == "AuthFailure.UnauthorizedOperation" or code.startswith("UnauthorizedOperation"):
                message = (f"腾讯云 PDF 解析权限不足（{code}），请为当前凭证授予 "
                           "ocr:SubmitMultimodalDocParseJob 和 ocr:DescribeMultimodalDocParseJob 权限；"
                           "也可通过 PDF_PARSING_SECRET_ID / PDF_PARSING_SECRET_KEY 配置独立的解析凭证")
            elif code == "FailedOperation.UnOpenError":
                message = f"腾讯云 PDF 解析服务未开通（{code}），请在腾讯云控制台开通多模态文档解析服务"
                retryable = False
            else:
                message = f"腾讯云 PDF 解析调用失败（{code}），请检查服务开通、权限和额度"
            raise TencentAPIError(ErrorCode.DOCUMENT_PARSE_FAILED, message, retryable)
        return result


def _read_object(client, bucket, key, limit):
    body = client.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        data = bytearray()
        for chunk in body.get_stream(chunk_size=64 * 1024):
            data.extend(chunk)
            if len(data) > limit:
                raise parse_error("PDF 解析结果超过大小限制")
        return bytes(data)
    finally:
        body.get_raw_stream().close()


def _load_job(client, bucket, key):
    try:
        return json.loads(_read_object(client, bucket, key, 2 * 1024 * 1024))
    except Exception as exc:
        if str(getattr(exc, "get_status_code", lambda: None)()) == "404":
            return {}
        raise


def _save_job(client, bucket, key, job):
    client.put_object(Bucket=bucket, Key=key, Body=json.dumps(job, ensure_ascii=False).encode(),
                      ACL="private", ContentType="application/json")


def _download_result(url, output):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not COS_HOST.fullmatch(parsed.netloc)
            or parsed.username or parsed.password or parsed.fragment):
        raise parse_error("腾讯云返回了无效的解析结果地址")
    size = 0
    with _private_http(), httpx.Client(timeout=120, trust_env=False, follow_redirects=False) as client:
        with client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response:
            response.raise_for_status()
            if int(response.headers.get("content-length", "0")) > MAX_ZIP_BYTES:
                raise parse_error("PDF 解析结果压缩包超过大小限制")
            for chunk in response.iter_bytes(64 * 1024):
                size += len(chunk)
                if size > MAX_ZIP_BYTES:
                    raise parse_error("PDF 解析结果压缩包超过大小限制")
                output.write(chunk)
    output.seek(0)


def _archive_entries(archive):
    """Validate the entire archive before writing any of its members."""
    entries, seen, total = [], set(), 0
    if len(archive.infolist()) > MAX_OUTPUT_FILES:
        raise parse_error("PDF 解析结果文件数量超过限制")
    for info in archive.infolist():
        name = info.filename
        path = PurePosixPath(name)
        if (not name or path.is_absolute() or ".." in path.parts or "\\" in name
                or any(ord(char) < 32 for char in name)
                or stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1
                or len(name.encode()) > 1000):
            raise parse_error("PDF 解析结果压缩包包含无效文件路径")
        if info.is_dir():
            continue
        if str(path) in seen:
            raise parse_error("PDF 解析结果包含重复文件路径")
        seen.add(str(path))
        total += info.file_size
        if total > MAX_OUTPUT_BYTES:
            raise parse_error("PDF 解析结果解压后超过大小限制")
        if path.suffix.lower() not in {".md", ".json", ".xml", ".png", ".jpg", ".jpeg", ".webp", ".gif"}:
            raise parse_error("PDF 解析结果包含不支持的文件类型")
        entries.append((info, str(path)))
    # Also reject file/directory collisions such as 'images.json' and 'images.json/a.md'.
    if any(str(parent) in seen for name in seen for parent in PurePosixPath(name).parents):
        raise parse_error("PDF 解析结果包含冲突文件路径")
    if not any(name.lower().endswith(".md") for _, name in entries):
        raise parse_error("PDF 解析结果缺少 Markdown 正文")
    return entries


def _outputs_visible(manager, scope, skill_files, paths):
    # Read the mounted path itself: COS HEAD alone misses negative mount caches.
    manifest_path = str(PurePosixPath(paths[0]).parent / "files.json")
    check = ("import json; from pathlib import Path; m=Path(" + repr(manifest_path) + "); "
             "print(m.is_file() and all(Path(p).is_file() and Path(p).stat().st_size==size "
             "for p,size in json.loads(m.read_text()).items()))")
    with manager.operation(scope, skill_files) as sandbox:
        result = manager.provider.run(sandbox, "python3 -c " + shlex.quote(check), timeout=30)
    return not result.exit_code and result.stdout.strip() == "True"


def _publish_archive(settings, manager, scope, skill_files, client, bucket, storage_key, root, archive):
    entries = _archive_entries(archive)
    paths, sizes = [], {}
    has_markdown_text = False
    with manager.operation(scope, skill_files) as sandbox:
        for info, relative in entries:
            path = root + "/result/" + relative
            # ZipFile validates CRC; keep at most one extracted member in memory.
            data = archive.read(info)
            if relative.lower().endswith(".md"):
                has_markdown_text = bool(data.decode("utf-8-sig").strip()) or has_markdown_text
            sandbox.files.write(path, BytesIO(data), user=settings.sandbox_user, request_timeout=60)
            paths.append(path)
            sizes[path] = len(data)
        if not has_markdown_text:
            raise parse_error("PDF 解析结果没有可读取的正文，请检查文档内容")
        manifest_path = root + "/files.json"
        sandbox.files.write(manifest_path, BytesIO(json.dumps(sizes).encode()),
                            user=settings.sandbox_user, request_timeout=60)
        manager.provider.flush(sandbox)
    paths.insert(0, manifest_path)
    # Commit the ready job only after outputs have reached durable private storage.
    for path in paths:
        key = mounted_object_key(settings, storage_key, path)
        client.head_object(Bucket=bucket, Key=key)
        client.put_object_acl(Bucket=bucket, Key=key, ACL="private")
    if not _outputs_visible(manager, scope, skill_files, paths):
        raise parse_error("PDF 解析结果已保存，但沙箱暂时无法读取，请重试", True)
    return paths


def _parse_one(settings, manager, scope, block, skill_files):
    bucket, region = mounted_storage(settings)
    client = cos_client(settings, region=region)
    row = manager.store.get(scope["user_id"], scope["thread_id"])
    storage_key = row["storage_key"] if row else scope["thread_id"]
    root = f"/workspace/parsed/{block['sha256']}/{PARSER_VERSION}"
    # Keep billing/task state outside the model-writable sandbox mount.
    owner = hashlib.sha256((scope["user_id"] + ":" + scope["thread_id"]).encode()).hexdigest()
    job_key = f"pdf-parser-jobs/{owner}/{block['sha256']}/{PARSER_VERSION}.json"
    job = _load_job(client, bucket, job_key)
    if job.get("status") == "ready":
        paths = job["paths"]
        if _outputs_visible(manager, scope, skill_files, paths):
            return job["parsed"]
        # Repair a stale mount without paying for another parse.
        try:
            # Read before opening the sandbox operation, which wraps SDK errors.
            # Missing output objects can be recovered from the saved provider task.
            cached = [(path, _read_object(client, bucket,
                mounted_object_key(settings, storage_key, path), MAX_OUTPUT_BYTES)) for path in paths]
        except Exception as exc:
            if str(getattr(exc, "get_status_code", lambda: None)()) != "404":
                raise
            job["status"] = "processing"
            _save_job(client, bucket, job_key, job)
        else:
            with manager.operation(scope, skill_files) as sandbox:
                for path, data in cached:
                    sandbox.files.write(path, BytesIO(data), user=settings.sandbox_user, request_timeout=60)
                manager.provider.flush(sandbox)
            if not _outputs_visible(manager, scope, skill_files, paths):
                raise parse_error("PDF 解析结果暂时无法读取，请重试", True)
            return job["parsed"]

    api = TencentDocumentClient(settings)
    if not job.get("task_id"):
        if job.get("status") == "submitting":
            raise parse_error("PDF 解析任务提交结果未知，请先在腾讯云核对任务，避免重复计费")
        # Sign the owned copy immediately before submission, not the frontend URL.
        source = client.get_presigned_download_url(Bucket=bucket, Key=block["object_key"],
                                                  Expired=settings.pdf_parsing_timeout_seconds + 300)
        job = {"status": "submitting", "parser": PARSER_VERSION}
        _save_job(client, bucket, job_key, job)
        try:
            submitted = api.call("SubmitMultimodalDocParseJob", {
                "FileUrl": source, "FileType": 1, "ResultType": 9, "EnableSubImg": True, "TaskType": 0})
        except TencentAPIError:
            job["status"] = "failed"
            _save_job(client, bucket, job_key, job)
            raise
        job.update(status="processing", task_id=submitted["TaskId"])
        _save_job(client, bucket, job_key, job)

    deadline = time.monotonic() + settings.pdf_parsing_timeout_seconds
    while True:
        result = api.call("DescribeMultimodalDocParseJob", {"TaskId": job["task_id"]})
        status = result.get("Status")
        if status == "Success":
            break
        if status == "Failed":
            job["status"] = "failed"
            job.pop("task_id", None)
            _save_job(client, bucket, job_key, job)
            raise parse_error("腾讯云 PDF 解析失败，请检查文件是否损坏、加密或超过页数限制", True)
        if status not in {"Created", "Processing"}:
            raise parse_error("腾讯云 PDF 解析任务状态异常，请核对任务后重试")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise parse_error("PDF 解析等待超时，重新发送相同文件可继续查询已有任务", True)
        time.sleep(min(settings.pdf_parsing_poll_seconds, remaining))

    with TemporaryFile("w+b") as output:
        _download_result(result["ResultUrl"], output)
        with ZipFile(output) as archive:
            paths = _publish_archive(settings, manager, scope, skill_files, client,
                                     bucket, storage_key, root, archive)
    parsed = dict(status="ready", parser=PARSER_VERSION,
                  markdown_paths=[p for p in paths[1:] if p.lower().endswith(".md")],
                  json_paths=[p for p in paths[1:] if p.lower().endswith(".json")],
                  resource_dir=root + "/result", success_pages=result.get("SuccessPageNum", 0),
                  failed_pages=result.get("FailedPages", []), failed_page_count=result.get("FailPageNum", 0))
    job.update(status="ready", paths=paths, parsed=parsed)
    _save_job(client, bucket, job_key, job)
    return parsed


def parse_pdf_attachments(settings, manager, scope, content, skill_files=()):
    if not parsing_enabled(settings):
        return content
    parsed_content = []
    for block in content:
        if not is_pdf(block):
            parsed_content.append(block)
            continue
        try:
            parsed = _parse_one(settings, manager, scope, block, skill_files)
        except AppError:
            raise
        except (BadZipFile, UnicodeError):
            raise parse_error("PDF 解析结果损坏或编码无效，请重试", True) from None
        except Exception:
            # HTTP/COS exception text may contain signed URLs and credentials.
            raise parse_error("PDF 解析未完成，请检查腾讯云服务、网络和存储权限；重发相同文件可恢复已有任务", True) from None
        parsed_content.append({**block, "parsed_document": parsed})
    return parsed_content
