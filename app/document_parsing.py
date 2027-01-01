"""Force document text extraction in the session sandbox before model execution."""

import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import shlex

from app.errors import AppError, ErrorCode
from app.object_storage import cos_client
from app.sandbox.delivery import mounted_object_key, mounted_storage


PARSER_VERSION = "pdf-text-v1"
EXTRACTOR = Path(__file__).parent / "sandbox" / "pdf_text.py"
WORD_EXTRACTOR = EXTRACTOR.with_name("word_text.py")
EXCEL_EXTRACTOR = EXTRACTOR.with_name("excel_text.py")
EXCEL_TYPES = {"xlsx", "xls"}
PARSER_VERSIONS = {"xlsx": "xlsx-text-v1", "xls": "xls-text-v1",
                   "pdf": PARSER_VERSION, "docx": "word-text-v2", "doc": "word-doc-text-v2"}
DOCUMENT_MIMES = {
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/pdf": "pdf", "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx"}
EXTRACTION_ERRORS = {
    "excel_missing": "沙箱缺少 Excel 解析组件，请安装 sandbox/requirements.txt 中的依赖",
    "invalid_excel": "Excel 无法读取，请检查格式、文件损坏或加密情况",
    "empty_excel": "Excel 工作簿没有可提取的单元格内容",
    "dependency_missing": "沙箱缺少 pypdf，请使用预装 pypdf 的沙箱模板",
    "encrypted": "暂不支持加密 PDF，请解密后重新上传文字版 PDF",
    "no_text": "文档没有可提取的文字，请上传包含文字的 Word 或文字版 PDF；当前不支持纯图片扫描件",
    "invalid_pdf": "PDF 无法读取，请检查文件是否损坏并重新上传",
    "invalid_word": "Word 文档无法读取，请检查文件是否损坏或加密，并重新上传",
    "office_missing": "沙箱缺少 Word 转换组件，请在镜像安装 LibreOffice Writer，或将文件另存为 .docx 后上传",
    "conversion_failed": "旧版 Word 转换失败，请确认沙箱安装了 LibreOffice Writer、文件未加密，或另存为 .docx 后上传",
    "source_changed": "沙箱中的文档与上传内容不一致，请重新上传",
    "limit_exceeded": "文档页数、大小或提取结果超过处理限制",
}


def is_pdf(block):
    return document_type(block) == "pdf"


def document_type(block):
    if block.get("type") != "file":
        return None
    suffix = PurePosixPath(block.get("file_name", "")).suffix.lower().lstrip(".")
    return DOCUMENT_MIMES.get(block.get("mime_type")) or (suffix if suffix in PARSER_VERSIONS else None)


def is_document(block):
    return document_type(block) is not None


def parsing_enabled(settings):
    return getattr(settings, "document_parsing_enabled", getattr(settings, "pdf_parsing_enabled", True))


def parse_error(message, retryable=False):
    return AppError(ErrorCode.DOCUMENT_PARSE_FAILED, message, retryable)


def _read_object(client, bucket, key, limit):
    body = client.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        data = bytearray()
        for chunk in body.get_stream(chunk_size=64 * 1024):
            data.extend(chunk)
            if len(data) > limit:
                raise parse_error("文档提取结果超过大小限制")
        return bytes(data)
    finally:
        body.get_raw_stream().close()


def _load_cache(client, bucket, key):
    try:
        return json.loads(_read_object(client, bucket, key, 2 * 1024 * 1024))
    except Exception as exc:
        if str(getattr(exc, "get_status_code", lambda: None)()) == "404":
            return {}
        raise


def _outputs_visible(manager, scope, skill_files, files):
    # Compare against private cache metadata, not a model-writable manifest.
    check = ("import hashlib,json; from pathlib import Path; files=json.loads(" + repr(json.dumps(files)) + "); "
             "print(all(Path(p).resolve()==Path(p) and Path(p).is_file() and Path(p).stat().st_size==m['size_bytes'] "
             "and hashlib.sha256(Path(p).read_bytes()).hexdigest()==m['sha256'] "
             "for p,m in files.items()))")
    with manager.operation(scope, skill_files) as sandbox:
        result = manager.provider.run(sandbox, "python3 -c " + shlex.quote(check), timeout=30)
    return not result.exit_code and result.stdout.strip() == "True"


def _short_inputs(manager, scope, skill_files, files):
    script = EXTRACTOR.with_name("input_alias.py").read_text(encoding="utf-8")
    command = shlex.join(["python3", "-c", script, json.dumps(files)])
    with manager.operation(scope, skill_files) as sandbox:
        result = manager.provider.run(sandbox, command, timeout=30)
        index = result.stdout.strip()
        if result.exit_code or not re.fullmatch(r"[0-9]{2,10}", index):
            return None
        manager.provider.flush(sandbox)
    return "/workspace/inputs/" + index


def _document_size(metadata):
    size = metadata["size_bytes"]
    stats = {"markdown_bytes": size, "estimated_tokens": (size + 2) // 3}
    if "total_chars" in metadata:
        stats["total_chars"] = metadata["total_chars"]
    return stats


def _parse_one(settings, manager, scope, block, skill_files):
    kind = document_type(block)
    version = PARSER_VERSIONS[kind]
    sha = block.get("sha256", "")
    source = PurePosixPath(block.get("path", ""))
    if (not re.fullmatch(r"[0-9a-f]{64}", sha) or ".." in source.parts
            or not source.is_relative_to("/workspace/uploads") or str(source) == "/workspace/uploads"):
        raise parse_error("文档尚未正确导入沙箱，请重新上传")
    bucket, region = mounted_storage(settings)
    client = cos_client(settings, region=region)
    row = manager.store.get(scope["user_id"], scope["thread_id"])
    storage_key = row["storage_key"] if row else scope["thread_id"]
    root = f"/workspace/parsed/{sha}/{version}/result"
    owner = hashlib.sha256((scope["user_id"] + ":" + scope["thread_id"]).encode()).hexdigest()
    cache_prefix = "pdf-text-cache" if kind == "pdf" else "document-text-cache"
    cache_key = f"{cache_prefix}/{owner}/{sha}/{version}.json"

    def persist(parsed, files):
        directory = _short_inputs(manager, scope, skill_files, files)
        if directory:
            parsed["input_dir"] = directory
            files.update({directory + "/" + PurePosixPath(path).name: meta for path, meta in files.items()})
        for path, metadata in files.items():
            key = mounted_object_key(settings, storage_key, path)
            head = client.head_object(Bucket=bucket, Key=key)
            if int(head["Content-Length"]) != metadata["size_bytes"]:
                raise parse_error("文档提取结果持久化校验失败，请重试", True)
            client.put_object_acl(Bucket=bucket, Key=key, ACL="private")
        if not _outputs_visible(manager, scope, skill_files, files):
            raise parse_error("文档提取结果暂时无法读取，请重试", True)
        cache = dict(status="ready", files=files, parsed=parsed)
        client.put_object(Bucket=bucket, Key=cache_key, Body=json.dumps(cache, ensure_ascii=False).encode(),
                          ACL="private", ContentType="application/json")
        return parsed

    cache = _load_cache(client, bucket, cache_key)
    if cache.get("status") == "ready":
        files = cache["files"]
        if _outputs_visible(manager, scope, skill_files, files):
            parsed = cache["parsed"]
            parsed.update(_document_size(files[root + "/document.md"]))
            if not parsed.get("input_dir"):
                return persist(parsed, files)
            return parsed

    # Only trusted code, an owned path and limits cross the sandbox boundary.
    # Normal extraction returns metadata only, never body text to the API worker.
    extractor = EXTRACTOR if kind == "pdf" else WORD_EXTRACTOR
    if kind in EXCEL_TYPES:
        extractor = EXCEL_EXTRACTOR
    output_names = ("document.md", "pages.json" if kind == "pdf" else "structure.json")
    args = [source, root, sha, getattr(settings, "attachment_max_bytes", 50 * 1024 * 1024)]
    if kind in EXCEL_TYPES:
        args.append(kind)
    elif kind != "pdf":
        args += [kind, getattr(settings, "document_parsing_office_command", "libreoffice")]
    command = "python3 -c " + shlex.quote(extractor.read_text(encoding="utf-8"))
    command += " " + " ".join(shlex.quote(str(arg)) for arg in args)
    with manager.operation(scope, skill_files) as sandbox:
        timeout = getattr(settings, "document_parsing_timeout_seconds", getattr(settings, "pdf_parsing_timeout_seconds", 120))
        result = manager.provider.run(sandbox, command, timeout=timeout)
        if result.exit_code in (124, 137):
            raise parse_error("文档文字提取超时或超过沙箱资源限制，请缩小文件后重试", True)
        try:
            output = json.loads(result.stdout)
        except (ValueError, TypeError):
            raise parse_error("沙箱文档文字提取未完成，请检查沙箱状态后重试", True) from None
        if result.exit_code or output.get("status") != "ready":
            # Never expose parser diagnostics, file contents or SDK errors.
            raise parse_error(EXTRACTION_ERRORS.get(output.get("error"), "沙箱文档文字提取失败，请检查文件后重试"))
        files = {root + "/" + name: output["files"][name] for name in output_names}
        manager.provider.flush(sandbox)
    parsed = dict(status="ready", parser=version, format=kind,
                  **_document_size(files[root + "/document.md"]),
                  markdown_paths=[root + "/document.md"], json_paths=[root + "/" + output_names[1]], resource_dir=root)
    parsed.update({key: output[key] for key in (
        "total_pages", "success_pages", "failed_pages", "failed_page_count", "line_count", "sheet_count", "cell_count", "warnings") if key in output})
    return persist(parsed, files)


def parse_document_attachments(settings, manager, scope, content, skill_files=()):
    if not parsing_enabled(settings):
        return content
    parsed_content = []
    for block in content:
        if not is_document(block):
            parsed_content.append(block)
            continue
        try:
            parsed = _parse_one(settings, manager, scope, block, skill_files)
        except AppError:
            raise
        except Exception:
            raise parse_error("文档文字提取未完成，请检查沙箱和存储状态后重试", True) from None
        parsed_content.append({**block, "parsed_document": parsed})
    return parsed_content
