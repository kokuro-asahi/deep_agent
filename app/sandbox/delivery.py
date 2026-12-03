"""Locate mounted COS objects and issue durable, integrity-checked artifact links."""

import base64
import hashlib
import hmac
import json
from pathlib import PurePosixPath
import re
from urllib.parse import quote


ARTIFACT_PATH = "/v1/artifacts/sandbox/"
ARTIFACT_URL_PATTERN = r"/v1/artifacts/sandbox/[A-Za-z0-9_-]+\.[0-9a-f]{64}/[^/?#\\\s]+"


def is_sandbox_artifact_url(url):
    return isinstance(url, str) and re.fullmatch(ARTIFACT_URL_PATTERN, url) is not None


def mounted_storage(settings):
    bucket = getattr(settings, "sandbox_cos_bucket", "") or settings.cos_bucket
    region = getattr(settings, "sandbox_cos_region", "") or settings.cos_region
    if not bucket or not region or not settings.cos_secret_id or not settings.cos_secret_key:
        raise ValueError("文件交付缺少 COS 配置")
    return bucket, region


def mounted_object_key(settings, storage_key, path):
    """Match the control-plane template; never guess a mount's bucket or prefix."""
    # The env-file spelling {reuse_key} avoids python-dotenv expanding ${...}.
    pattern = getattr(settings, "sandbox_cos_path", "").strip("/").replace("${reuse_key}", "{reuse_key}")
    parts = pattern.split("/")
    remainder = pattern.replace("{reuse_key}", "")
    if (parts.count("{reuse_key}") != 1 or any(p in {"", ".", ".."} for p in parts)
            or any(c in remainder for c in "{}\\") or any(ord(c) < 32 for c in pattern)):
        raise ValueError("请配置 SANDBOX_COS_PATH，例如 data/{reuse_key}，与存储模板路径模式一致")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", storage_key):
        raise ValueError("会话 COS 存储键无效")
    source = PurePosixPath(path)
    if (not source.is_absolute() or ".." in source.parts
            or not source.is_relative_to("/workspace") or str(source) == "/workspace"):
        raise ValueError("交付文件必须位于 /workspace")
    return pattern.replace("{reuse_key}", storage_key) + "/" + str(source.relative_to("/workspace"))


def _signature(settings, payload):
    if not settings.cos_secret_key:
        raise ValueError("文件交付缺少 COS 配置")
    return hmac.new(settings.cos_secret_key.encode(), b"sandbox-artifact-v1:" + payload.encode(),
                    hashlib.sha256).hexdigest()


def artifact_url(settings, scope, *, bucket, region, key, name, mime_type, size, etag, preview=False, inline=False):
    # Sign object descriptors so clients cannot replace their storage targets.
    # The bundled workspace adds its own login check on its separate URL prefix.
    descriptor = dict(user_id=scope["user_id"], thread_id=scope["thread_id"], bucket=bucket,
                      region=region, key=key, file_name=name, mime_type=mime_type,
                      size_bytes=size, etag=etag, preview=preview)
    if inline:
        descriptor["inline"] = True
    payload = base64.urlsafe_b64encode(json.dumps(descriptor, separators=(",", ":"),
                                                 ensure_ascii=True).encode()).decode().rstrip("=")
    if len(payload) + 65 > 8192:
        raise ValueError("文件路径过长，无法生成交付链接")
    return f"{ARTIFACT_PATH}{payload}.{_signature(settings, payload)}/{quote(name, safe='')}"


def decode_artifact(settings, token):
    try:
        if len(token) > 8192:
            raise ValueError
        payload, signature = token.split(".")
        if not hmac.compare_digest(_signature(settings, payload), signature):
            raise ValueError
        return json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, TypeError, UnicodeError) as exc:
        raise ValueError("文件链接无效") from exc
