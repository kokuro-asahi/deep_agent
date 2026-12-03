"""Same-origin uploads for the bundled frontend; external frontends keep their own COS."""

from datetime import datetime, timedelta, timezone
import hashlib
import mimetypes
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile

from app.attachments import MAX_IMAGE_BYTES, _image_url, source_hosts, validate_file_name
from app.auth import get_current_user
from app.config import get_settings
from app.errors import AppError, ErrorCode, error_info
from app.object_storage import cos_client
from app.schemas import CurrentUser


router = APIRouter(prefix="/v1/attachments", tags=["attachments"])
UPLOAD_URL_SECONDS = 3600


def upload_error(status, message, retryable=False):
    return HTTPException(status, detail={"error": error_info(
        ErrorCode.ATTACHMENT_UPLOAD_FAILED, message, retryable)})


@router.post("", status_code=201)
def upload_attachment(response: Response, file: UploadFile = File(...),
                      user: CurrentUser = Depends(get_current_user)):
    return store_attachment(response, file, user.user_id)


def store_attachment(response: Response, file: UploadFile, user_id: str):
    settings = get_settings()
    try:
        if not settings.sandbox_enabled or settings.agent_backend != "deepagents":
            raise upload_error(503, "当前服务未启用附件所需的沙箱")
        name = file.filename or ""
        try:
            validate_file_name(name)
        except ValueError:
            raise upload_error(422, "文件名无效") from None
        host = f"{settings.cos_bucket}.cos.{settings.cos_region}.myqcloud.com"
        if host not in source_hosts(settings):
            raise upload_error(503, "当前网页上传桶未配置为允许的附件来源")
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        image = mime.startswith("image/") or (file.content_type or "").startswith("image/")
        limit = min(settings.attachment_max_bytes, MAX_IMAGE_BYTES) if image else settings.attachment_max_bytes
        if file.size is not None and file.size > limit:
            raise upload_error(413, "图片最大 10 MiB" if image else f"文件最大 {limit // (1024 * 1024)} MiB")
        size = 0
        digest = hashlib.sha256()
        while chunk := file.file.read(64 * 1024):
            size += len(chunk)
            if size > limit:
                raise upload_error(413, "文件超过大小限制")
            digest.update(chunk)
        file.file.seek(0)
        if image:
            try:
                actual_mime, _ = _image_url(file.file, size)
            except AppError:
                raise upload_error(422, "图片内容无效，仅支持 PNG、JPEG、WebP，最多 2000 万像素") from None
            if mime != actual_mime:
                raise upload_error(422, "图片内容与扩展名不符，请使用正确的图片扩展名")
        upload_id = uuid4().hex
        owner = hashlib.sha256(user_id.encode()).hexdigest()[:24]
        key = f"frontend-uploads/{owner}/{upload_id}/{name}"
        client = cos_client(settings)
        client.put_object(Bucket=settings.cos_bucket, Key=key, Body=file.file, ACL="private",
                          ContentType=mime, Metadata={"x-cos-meta-sha256": digest.hexdigest()})
        url = client.get_presigned_download_url(Bucket=settings.cos_bucket, Key=key,
                                                Expired=UPLOAD_URL_SECONDS)
        response.headers["Cache-Control"] = "no-store"
        return dict(type="image" if image else "file", url=url, file_name=name, mime_type=mime,
                    size_bytes=size, source_file_id=upload_id,
                    expires_at=(datetime.now(timezone.utc) + timedelta(seconds=UPLOAD_URL_SECONDS)).isoformat())
    except HTTPException:
        raise
    except Exception:
        raise upload_error(502, "附件上传失败，请稍后重试", True) from None
    finally:
        file.file.close()
