"""Resolve durable artifact descriptors at the public API boundary."""

from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlsplit

from pydantic import BaseModel

from app.config import get_settings
from app.object_storage import cos_client
from app.sandbox.delivery import decode_artifact, is_sandbox_artifact_url


ARTIFACT_LINK_SECONDS = 3600


def public_artifact_links(value, *, user_id):
    """Return a copy with fresh COS URLs; never persist expiring signatures."""
    settings = None
    clients, resolved = {}, {}
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=ARTIFACT_LINK_SECONDS)).isoformat()

    def resolve(url, *, preview=False):
        nonlocal settings
        if not is_sandbox_artifact_url(url):
            return url, False
        cache_key = (url, preview)
        if cache_key in resolved:
            return resolved[cache_key]
        try:
            settings = settings or get_settings()
            token, encoded_name = urlsplit(url).path.rsplit('/', 2)[-2:]
            file = decode_artifact(settings, token)
            if file['user_id'] != user_id or file['file_name'] != unquote(encoded_name):
                return url, False
            region = file['region']
            if region not in clients:
                clients[region] = cos_client(settings, region=region)
            client = clients[region]
            metadata = client.head_object(Bucket=file['bucket'], Key=file['key'])
            if metadata['ETag'] != file['etag'] or int(metadata['Content-Length']) != file['size_bytes']:
                return url, False
            inline = preview or file['preview'] or file.get('inline', False)
            direct = client.get_presigned_download_url(
                Bucket=file['bucket'], Key=file['key'], Expired=ARTIFACT_LINK_SECONDS, Params={
                    'response-content-type': file['mime_type'],
                    'response-content-disposition': f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(file['file_name'], safe='')}",
                })
            resolved[cache_key] = (direct, True)
        except Exception:
            # Preserve the durable endpoint's 404/409/retry behavior if storage
            # cannot currently resolve this object. Never expose SDK errors.
            resolved[cache_key] = (url, False)
        return resolved[cache_key]

    def visit(item):
        if isinstance(item, BaseModel):
            item = item.model_dump()
        if isinstance(item, list):
            return [visit(child) for child in item]
        if not isinstance(item, dict):
            return item
        result = {key: visit(child) for key, child in item.items()}
        signed = False
        for key in ('url', 'preview_url'):
            if isinstance(item.get(key), str):
                result[key], changed = resolve(item[key], preview=key == 'preview_url')
                signed = signed or changed
        if signed:
            result['expires_at'] = expires_at
        return result

    return visit(value)
