"""Read a session's saved workspace without creating or waking its sandbox."""

from io import BytesIO
import re
import os
import subprocess
from tempfile import TemporaryDirectory
from pathlib import Path
from threading import BoundedSemaphore
from pathlib import PurePosixPath
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

from fastapi import HTTPException
from fastapi.responses import RedirectResponse, Response

from app.object_storage import cos_client
from app.sandbox.delivery import mounted_object_key, mounted_storage
from app.sandbox.store import SandboxStore

MAX_TEXT_PREVIEW_BYTES = 256 * 1024
MAX_MEDIA_PREVIEW_BYTES = 50 * 1024 * 1024
MAX_DOCX_EXPANDED_BYTES = 100 * 1024 * 1024
MAX_DOCX_ENTRIES = 4096
TEXT_EXTENSIONS = {'.txt', '.md', '.markdown', '.json', '.jsonl', '.csv', '.tsv', '.log', '.py',
                   '.js', '.jsx', '.ts', '.tsx', '.css', '.html', '.htm', '.xml', '.svg', '.yaml',
                   '.yml', '.toml', '.ini', '.sql', '.sh', '.bash', '.r', '.c', '.cpp', '.h', '.go', '.rs'}
IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
               '.gif': 'image/gif', '.webp': 'image/webp'}


def workspace_directory(path):
    directory = PurePosixPath(path)
    if (not directory.is_absolute() or not directory.is_relative_to("/workspace")
            or ".." in directory.parts or "\\" in path or any(ord(c) < 32 for c in path)):
        raise HTTPException(status_code=400, detail="目录必须位于当前工作区")
    return str(directory)


def list_workspace_files(settings, user_id, thread_id, path="/workspace", cursor="", *, store=None):
    path = workspace_directory(path)
    enabled = settings.sandbox_enabled and settings.agent_backend == "deepagents"
    response = dict(enabled=enabled, initialized=False, path=path, entries=[], next_cursor=None)
    if not enabled:
        return response
    row = (store or SandboxStore()).get(user_id, thread_id)
    if not row:
        return response
    response["initialized"] = True
    try:
        bucket, region = mounted_storage(settings)
        # A sentinel child lets the shared mapping helper handle the root too.
        prefix = mounted_object_key(settings, row["storage_key"], path + "/.listing").rsplit("/", 1)[0] + "/"
        if cursor and not cursor.startswith(prefix):
            raise HTTPException(status_code=400, detail="文件列表分页位置无效，请刷新")
        result = cos_client(settings, region=region).list_objects(
            Bucket=bucket, Prefix=prefix, Delimiter="/", Marker=cursor, MaxKeys=100)

        entries = []

        def entry(key, kind, **metadata):
            if not key.startswith(prefix):
                return
            name = key[len(prefix):].removesuffix("/") if kind == "directory" else key[len(prefix):]
            if (not name or name in {".", ".."} or "/" in name or "\\" in name
                    or any(ord(c) < 32 for c in name)):
                return
            entries.append(dict(name=name, path=path + "/" + name, kind=kind, **metadata))

        for folder in result.get("CommonPrefixes", []):
            entry(folder["Prefix"], "directory")
        for file in result.get("Contents", []):
            entry(file["Key"], "file", size_bytes=int(file["Size"]), modified_at=file.get("LastModified"))
        entries.sort(key=lambda item: (item["kind"] != "directory", item["name"].casefold()))
        truncated = str(result.get("IsTruncated", "false")).lower() == "true"
        next_cursor = result.get("NextMarker") if truncated else None
        if truncated and (not next_cursor or not next_cursor.startswith(prefix) or next_cursor == cursor):
            raise ValueError("Invalid COS pagination")
        return dict(response, entries=entries, next_cursor=next_cursor)
    except HTTPException:
        raise
    except ValueError as exc:
        raise HTTPException(status_code=503, detail="工作区存储配置或文件列表异常，请检查挂载配置") from exc
    except Exception as exc:
        # SDK exceptions may contain credentials or signed URLs.
        raise HTTPException(status_code=502, detail="工作区文件加载失败，请检查存储读取权限或稍后重试") from exc


def _file_error(exc):
    status = str(getattr(exc, 'get_status_code', lambda: None)())
    if status == '404':
        return HTTPException(status_code=404, detail='文件不存在或尚未同步，请刷新后重试')
    if status == '412':
        return HTTPException(status_code=409, detail='文件已更新，请重新打开预览')
    return HTTPException(status_code=502, detail='文件读取失败，请稍后重试')


def _workspace_file(settings, user_id, thread_id, path):
    path = workspace_directory(path)
    if path == '/workspace':
        raise HTTPException(status_code=400, detail='请选择文件')
    if not settings.sandbox_enabled or settings.agent_backend != 'deepagents':
        raise HTTPException(status_code=404, detail='工作区尚未启用')
    row = SandboxStore().get(user_id, thread_id)
    if not row:
        raise HTTPException(status_code=404, detail='当前会话尚无工作文件')
    try:
        bucket, region = mounted_storage(settings)
        key = mounted_object_key(settings, row['storage_key'], path)
        client = cos_client(settings, region=region)
        metadata = client.head_object(Bucket=bucket, Key=key)
        return path, client, bucket, key, metadata
    except ValueError as exc:
        raise HTTPException(status_code=503, detail='工作区存储配置异常') from exc
    except Exception as exc:
        raise _file_error(exc) from exc


def _file_kind(path):
    suffix = PurePosixPath(path).suffix.lower()
    if suffix in TEXT_EXTENSIONS or not suffix:
        return 'text', 'text/plain'
    if suffix in {'.doc', '.pptx'}:
        return 'office', 'application/pdf'
    if suffix == '.pdf':
        return 'pdf', 'application/pdf'
    if suffix == '.xlsx':
        return 'excel', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    if suffix == '.xls':
        return 'excel', 'application/vnd.ms-excel'
    if suffix == '.docx':
        return 'docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
    if suffix in IMAGE_TYPES:
        return 'image', IMAGE_TYPES[suffix]
    if suffix == '.mp4':
        return 'video', 'video/mp4'
    return 'unsupported', 'application/octet-stream'


def _read_file(client, bucket, key, metadata, limit, *, partial=False):
    size = int(metadata['Content-Length'])
    if not size:
        return b''
    params = dict(Bucket=bucket, Key=key, IfMatch=metadata['ETag'])
    if partial and size > limit:
        params['Range'] = f'bytes=0-{limit - 1}'
    elif size > limit:
        raise HTTPException(status_code=413, detail='文件较大，请下载后查看')
    body = None
    try:
        body = client.get_object(**params)['Body']
        content = bytearray()
        for chunk in body.get_stream(chunk_size=64 * 1024):
            content.extend(chunk)
            if len(content) > limit:
                raise HTTPException(status_code=413, detail='文件较大，请下载后查看')
        if len(content) != min(size, limit):
            raise HTTPException(status_code=502, detail='文件内容不完整，请重新打开预览')
        return bytes(content)
    except HTTPException:
        raise
    except Exception as exc:
        raise _file_error(exc) from exc
    finally:
        if body is not None:
            body.get_raw_stream().close()


def preview_workspace_file(settings, user_id, thread_id, path):
    path, client, bucket, key, metadata = _workspace_file(settings, user_id, thread_id, path)
    kind, mime = _file_kind(path)
    size = int(metadata['Content-Length'])
    data = dict(path=path, name=PurePosixPath(path).name, kind=kind, mime_type=mime,
                size_bytes=size, truncated=False)
    if kind == 'text':
        content = _read_file(client, bucket, key, metadata, MAX_TEXT_PREVIEW_BYTES, partial=True)
        if b'\x00' in content:
            return dict(data, kind='unsupported', reason='该文件为二进制内容，请下载后查看')
        return dict(data, text=content.decode('utf-8-sig', errors='replace'),
                    truncated=size > MAX_TEXT_PREVIEW_BYTES)
    if kind in {'image', 'pdf', 'docx', 'excel', 'office'} and size > MAX_MEDIA_PREVIEW_BYTES:
        return dict(data, kind='unsupported', reason='文件超过 50 MB，请下载后查看')
    return data


def _legacy_excel(content):
    # Early BIFF worksheets can start directly with a BOF record.
    if len(content) >= 8 and content[:4] in {
        b'\x09\x00\x04\x00', b'\x09\x02\x06\x00', b'\x09\x04\x06\x00',
        b'\x09\x08\x08\x00', b'\x09\x08\x10\x00',
    }:
        return content[6:8] in (b'\x10\x00', b'\x05\x00')
    # Excel-compatible exports may contain SpreadsheetML or an HTML table.
    encoding = 'utf-16' if content.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    start = content[:65536].decode(encoding, errors='replace').lstrip().lower()
    if re.match(r'<(?:\?xml\b|(?:\w+:)?workbook\b)', start):
        if 'urn:schemas-microsoft-com:office:spreadsheet' in start and re.search(r'<(?:\w+:)?workbook\b', start):
            return True
    return bool(re.match(r'<(?:!doctype\s+html\b|html\b|table\b|head\b|body\b)', start)
                and re.search(r'<table[\s>]', start) and re.search(r'<tr[\s>]', start))


_office_slots = BoundedSemaphore(2)


def _office_pdf(settings, suffix, content):
    if suffix == '.doc' and not content.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):
        raise HTTPException(415, '无法识别 DOC 文件，请下载后查看')
    if not _office_slots.acquire(blocking=False):
        raise HTTPException(503, '预览服务繁忙，请稍后重试')
    try:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / ('preview' + suffix)
            source.write_bytes(content)
            result = subprocess.run([
                getattr(settings, 'ppt_preview_command', 'libreoffice'),
                '-env:UserInstallation=' + (root / 'profile').as_uri(),
                '--headless', '--norestore', '--convert-to',
                'pdf:impress_pdf_Export' if suffix == '.pptx' else 'pdf:writer_pdf_Export',
                '--outdir', directory, str(source),
            ], cwd=directory, env={'HOME': directory, 'PATH': os.defpath, 'LANG': 'C.UTF-8'},
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=getattr(settings, 'ppt_preview_timeout_seconds', 90))
            output = root / 'preview.pdf'
            if result.returncode or not output.is_file():
                raise HTTPException(415, '文档转换失败，请检查文件是否损坏或加密')
            if output.stat().st_size > MAX_MEDIA_PREVIEW_BYTES:
                raise HTTPException(413, '转换后的 PDF 超过 50 MB，请下载原文件查看')
            return output.read_bytes()
    except subprocess.TimeoutExpired:
        raise HTTPException(504, '文档预览超时，请下载后查看') from None
    except OSError:
        raise HTTPException(503, '文档转换服务不可用，请下载后查看') from None
    finally:
        _office_slots.release()


def workspace_file_content(settings, user_id, thread_id, path, *, download=False):
    path, client, bucket, key, metadata = _workspace_file(settings, user_id, thread_id, path)
    name = quote(PurePosixPath(path).name, safe='')
    kind, mime = _file_kind(path)
    if download or kind == 'video':
        try:
            url = client.get_presigned_download_url(Bucket=bucket, Key=key, Expired=300, Params={
                'response-content-type': 'application/octet-stream' if download else mime,
                'response-content-disposition': f"{'attachment' if download else 'inline'}; filename*=UTF-8''{name}",
            })
            return RedirectResponse(url, status_code=307, headers={
                'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            })
        except Exception as exc:
            raise _file_error(exc) from exc
    if kind not in {'image', 'pdf', 'docx', 'excel', 'office'}:
        raise HTTPException(status_code=415, detail='该格式请使用文本预览或下载查看')
    content = _read_file(client, bucket, key, metadata, MAX_MEDIA_PREVIEW_BYTES)
    # Some exporters use the .xls suffix for an OOXML workbook.
    archive_format = path.lower().endswith('.pptx') or kind == 'docx' or (kind == 'excel' and (
        path.lower().endswith('.xlsx') or content.startswith(b'PK\x03\x04')))
    if archive_format:
        required = {'office': 'ppt/presentation.xml', 'docx': 'word/document.xml', 'excel': 'xl/workbook.xml'}[kind]
        # Bound the archive before a browser expands it. Downloads remain available
        # for files that are too large or cannot be rendered.
        try:
            with ZipFile(BytesIO(content)) as archive:
                entries = archive.infolist()
                if len(entries) > MAX_DOCX_ENTRIES or sum(item.file_size for item in entries) > MAX_DOCX_EXPANDED_BYTES:
                    raise HTTPException(status_code=413, detail='文档展开后过大，请下载后查看')
                names = [item.filename for item in entries]
                if (len(set(names)) != len(names) or required not in names
                        or '[Content_Types].xml' not in names or any(item.flag_bits & 1 for item in entries)):
                    raise BadZipFile()
        except (BadZipFile, ValueError):
            raise HTTPException(status_code=415, detail={'office': 'PPTX ', 'docx': 'Word ', 'excel': 'Excel '}[kind] + '文档无法读取，请检查文件是否损坏或加密，或下载后查看') from None
    if kind == 'excel' and not archive_format and not content.startswith(bytes.fromhex('D0CF11E0A1B11AE1')):
        if not _legacy_excel(content):
            raise HTTPException(status_code=415, detail='无法识别 Excel 格式，请另存为 XLSX 后重试或下载原文件')
        # Only hand bytes to the preview worker. Never render an HTML export inline.
        return Response(content, media_type='application/octet-stream', headers={
            'Content-Disposition': f"attachment; filename*=UTF-8''{name}",
            'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
        })
    if kind == 'office':
        content = _office_pdf(settings, PurePosixPath(path).suffix.lower(), content)
        archive_format = False
        name = name.rsplit('.', 1)[0] + '.pdf'
    signatures = {'image/png': content.startswith(b'\x89PNG\r\n\x1a\n'),
                  'image/jpeg': content.startswith(b'\xff\xd8\xff'),
                  'image/gif': content.startswith((b'GIF87a', b'GIF89a')),
                  'image/webp': content.startswith(b'RIFF') and content[8:12] == b'WEBP',
                  'application/pdf': content.startswith(b'%PDF-')}
    if kind != 'excel' and not archive_format and not signatures.get(mime):
        raise HTTPException(status_code=415, detail='文件内容与格式不符，请下载后查看')
    return Response(content, media_type=mime, headers={
        'Content-Disposition': f"inline; filename*=UTF-8''{name}",
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff',
    })
