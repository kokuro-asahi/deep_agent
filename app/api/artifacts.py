"""Serve generated PDF previews inline when COS forces attachment downloads."""

import re
from urllib.parse import quote, urlparse

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import RedirectResponse, Response

from app.auth import get_current_user
from app.business_store import business_store
from app.config import get_settings
from app.object_storage import cos_client
from app.sandbox.delivery import decode_artifact
from app.schemas import CurrentUser


router = APIRouter(prefix="/v1/artifacts", tags=["artifacts"], dependencies=[Depends(get_current_user)])
MAX_PREVIEW_BYTES = 50 * 1024 * 1024


@router.get("/sandbox/{token}/{file_name}")
def sandbox_artifact(token: str, file_name: str, user: CurrentUser = Depends(get_current_user)) -> Response:
    settings = get_settings()
    try:
        file = decode_artifact(settings, token)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="文件链接无效") from exc
    if file["user_id"] != user.user_id or file["file_name"] != file_name:
        raise HTTPException(status_code=404, detail="文件不存在")
    if not business_store.get_thread(user.user_id, file["thread_id"]):
        raise HTTPException(status_code=404, detail="会话不存在")

    try:
        client = cos_client(settings, region=file["region"])
        if not file["preview"]:
            inline = file.get("inline", False)
            if inline and file["mime_type"] not in {"image/png", "image/jpeg", "image/webp", "video/mp4"}:
                raise HTTPException(status_code=400, detail="不支持的媒体预览类型")
            metadata = client.head_object(Bucket=file["bucket"], Key=file["key"])
            if (metadata["ETag"] != file["etag"]
                    or int(metadata["Content-Length"]) != file["size_bytes"]):
                raise HTTPException(status_code=409, detail="原文件已被修改，请重新交付")
            url = client.get_presigned_download_url(
                Bucket=file["bucket"], Key=file["key"], Expired=300, Params={
                    "response-content-type": file["mime_type"],
                    "response-content-disposition": f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(file_name, safe='')}",
                })
            return RedirectResponse(url, status_code=307, headers={
                "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
            })

        if file["mime_type"] != "application/pdf" or file["size_bytes"] > MAX_PREVIEW_BYTES:
            raise HTTPException(status_code=400, detail="预览文件无效")
        result = client.get_object(Bucket=file["bucket"], Key=file["key"], IfMatch=file["etag"])
        body = result["Body"]
        content = bytearray()
        try:
            for chunk in body.get_stream(chunk_size=64 * 1024):
                content.extend(chunk)
                if len(content) > MAX_PREVIEW_BYTES:
                    raise ValueError("Preview exceeds size limit")
        finally:
            body.get_raw_stream().close()
        if len(content) != file["size_bytes"] or not content.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF")
        return Response(bytes(content), media_type="application/pdf", headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(file_name, safe='')}",
            "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        })
    except HTTPException:
        raise
    except Exception as exc:
        status = str(getattr(exc, "get_status_code", lambda: None)())
        if status == "404":
            raise HTTPException(status_code=404, detail="文件不存在或已被删除") from exc
        if status == "412":
            raise HTTPException(status_code=409, detail="原文件已被修改，请重新交付") from exc
        raise HTTPException(status_code=502, detail="文件加载失败，请稍后重试") from exc


@router.get("/ppt-preview")
def ppt_preview(url: str = Query(min_length=1, max_length=8192)) -> Response:
    settings = get_settings()
    host = f"{settings.cos_bucket}.cos.{settings.cos_region}.myqcloud.com"
    prefix = quote(settings.ppt_upload_prefix.strip("/"), safe="/")
    path_prefix = f"/{prefix}/" if prefix else "/"
    try:
        parsed = urlparse(url)
        valid = (parsed.scheme == "https" and parsed.netloc == host
                 and not parsed.query and not parsed.fragment and not parsed.username and not parsed.password
                 and re.fullmatch(re.escape(path_prefix) + r"ppt_[0-9a-f]{32}/preview\.pdf", parsed.path))
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(status_code=400, detail="预览地址无效")

    try:
        content = bytearray()
        # Only our generated PDF objects can be fetched; never follow redirects.
        with httpx.stream("GET", url, timeout=30, follow_redirects=False) as upstream:
            upstream.raise_for_status()
            for chunk in upstream.iter_bytes():
                content.extend(chunk)
                if len(content) > MAX_PREVIEW_BYTES:
                    raise ValueError("Preview exceeds size limit")
        if not content.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF")
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="预览加载失败，请稍后重试或下载 PPT") from exc
    return Response(bytes(content), media_type="application/pdf", headers={
        "Content-Disposition": 'inline; filename="preview.pdf"',
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff",
    })
