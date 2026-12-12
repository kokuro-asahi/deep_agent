"""MiniMax-H3 tools: submit once, resume polling, and deliver MP4 through COS."""

import base64
import hashlib
import json
import mimetypes
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit
import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.image_references import _read_workspace, _source, load_reference_images
from app.sandbox.delivery import mounted_storage
from app.sandbox.generated import GeneratedMediaStore
from app.sandbox.backend import execution_scope
from app.video_store import VideoCapacityError, VideoJobStore


AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
MAX_MEDIA_BYTES = 64 * 1024 * 1024


class VideoOptions(BaseModel):
    """MiniMax-H3 Ref2VA settings; default 5 seconds, 768p and 50 steps."""

    model_config = ConfigDict(extra="forbid")
    seconds: int = Field(default=5, ge=4, le=15, strict=True)
    short_edge: int = Field(default=768, strict=True)
    aspect_ratio: str = "16:9"
    steps: int = Field(default=50, ge=2, le=80, strict=True)
    seed: int = Field(default=42, ge=0, le=9223372036854775807, strict=True)
    shift: float = Field(default=12.0, ge=0.1, le=20)
    audio_flow_shift: float = Field(default=3.0, ge=0.1, le=20)

    def payload(self):
        if self.short_edge != 768:
            raise ValueError("当前 MiniMax-H3 服务使用 short_edge=768")
        if self.aspect_ratio not in {"16:9", "9:16", "1:1", "4:3", "3:4"}:
            raise ValueError("aspect_ratio 可选：16:9、9:16、1:1、4:3、3:4")
        return dict(model="MiniMax-H3", task="ref2va", seconds=self.seconds,
                    target=dict(short_edge=self.short_edge, aspect_ratio=self.aspect_ratio,
                                duration_seconds=float(self.seconds)),
                    num_inference_steps=self.steps, seed=self.seed,
                    flow_shift=self.shift, audio_flow_shift=self.audio_flow_shift,
                    num_outputs_per_prompt=1)


class VideoHTTPError(RuntimeError):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(f"视频服务 HTTP {status}：{detail}")


class VideoClient:
    def __init__(self, base_url):
        # Direct intranet requests must bypass HTTP_PROXY, without retrying POST.
        self.http = httpx.Client(base_url=base_url.rstrip("/") + "/", trust_env=False,
                                 follow_redirects=False, timeout=httpx.Timeout(120, connect=10))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.http.close()

    def _json(self, response, expected=200):
        if response.status_code != expected:
            try:
                data = response.json()
                detail = data.get("detail") or data.get("error") or "服务返回异常"
                if isinstance(detail, dict):
                    detail = detail.get("message", "服务返回异常")
            except (ValueError, AttributeError):
                detail = "服务返回异常"
            raise VideoHTTPError(response.status_code, str(detail)[:1500])
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("视频服务响应不是 JSON 对象")
        return data

    def submit(self, payload):
        # Native SGLang acknowledges queued jobs with 200, rather than Wan's 202.
        return _validate_job(self._json(self.http.post("v1/videos", json=payload)))

    def get(self, video_id):
        _video_id(video_id)
        job = self._json(self.http.get(f"v1/videos/{video_id}", timeout=httpx.Timeout(30, connect=10)))
        job = _validate_job(job)
        if job["id"] != video_id:
            raise ValueError("视频服务查询返回了不匹配的任务 ID")
        return job

    def download(self, video_id, path, limit):
        _video_id(video_id)
        with self.http.stream("GET", f"v1/videos/{video_id}/content") as response:
            if response.status_code != 200:
                response.read()
                self._json(response)
            if response.headers.get("content-type", "").split(";")[0].strip() != "video/mp4":
                raise ValueError("视频服务下载接口未返回 MP4")
            expected = int(response.headers.get("content-length", "0"))
            if expected > limit:
                raise ValueError("视频超过下载大小限制")
            count = 0
            head = bytearray()
            with path.open("wb") as output:
                for chunk in response.iter_bytes(1024 * 1024):
                    count += len(chunk)
                    if count > limit:
                        raise ValueError("视频超过下载大小限制")
                    if len(head) < 12:
                        head.extend(chunk[:12 - len(head)])
                    output.write(chunk)
            if count == 0 or (expected and count != expected) or head[4:8] != b"ftyp":
                raise ValueError("视频内容不完整或不是有效 MP4，请重试下载同一任务")


def _video_id(value):
    # Preserve access to historical Wan jobs while accepting native SGLang UUIDs.
    if not isinstance(value, str) or not re.fullmatch(
            r"(?:video_[A-Za-z0-9_-]+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})", value):
        raise ValueError("视频任务 ID 无效")


def _validate_job(job):
    _video_id(job.get("id"))
    job = dict(job)
    if job.get("status") == "in_progress":
        job["status"] = "processing"
    if job.get("status") not in {"queued", "processing", "completed", "failed"}:
        raise ValueError("视频服务返回未知任务状态")
    if isinstance(job.get("error"), dict):
        job["error"] = str(job["error"].get("message") or "视频生成失败")[:1500]
    return job


def _context():
    settings = get_settings()
    if not settings.video_generation_enabled:
        raise ValueError("视频生成尚未启用")
    scope = execution_scope()  # Authenticated main-agent context, never model-supplied IDs.
    mounted_storage(settings)
    return settings, scope, VideoJobStore()


def _public(row):
    result = {key: row.get(key) for key in ("task_id", "kind", "video_id", "status")}
    if row.get("request_key"):
        result["request_key"] = row["request_key"]
    result.update(row.get("details") or {})
    if row["status"] in {"submitting", "unknown"}:
        result["next_action"] = "提交结果尚未确认，禁止自动重提。请维护方按 task_id 核对服务任务并恢复记录。"
    elif row["status"] in {"queued", "processing"}:
        result["next_action"] = "已提交，调用 get_video_status 等待同一 task_id，禁止重复生成。"
    elif row["status"] == "completed":
        result["next_action"] = "调用 download_video 交付 MP4。"
    elif row["status"] == "failed":
        result["next_action"] = "向用户报告失败原因，不要无限重试。"
    if row.get("delivery"):
        result["delivery"] = row["delivery"]
        result["next_action"] = "视频已交付，可调用 download_video 取回同一文件。"
    return result


def _details(job):
    # The remote URL is intranet-only; only the download tool returns a delivery URL.
    return {key: job[key] for key in ("model", "seed", "result", "error", "elapsed_seconds",
                                    "progress", "size", "seconds", "inference_time_s") if key in job}


def _i2v_pool(settings):
    configured = getattr(settings, "wan_i2v_base_urls", ())
    urls = tuple(dict.fromkeys(url.rstrip("/") for url in configured)) or (settings.wan_i2v_base_url.rstrip("/"),)
    for url in urls:
        parsed = urlsplit(url)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise ValueError("视频服务必须配置为不含凭证和查询参数的 HTTP(S) 根地址")
    capacity = min(4, len(urls)) if configured else max(1, min(4, getattr(settings, "wan_i2v_concurrency", 1)))
    return urls[:4], capacity


def _submit(kind, image, prompt, audio, parameters, request_key=""):
    settings, scope, store = _context()
    if request_key and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", request_key):
        raise ValueError("request_key 必须是 1–128 位字母、数字或 _ . : -，并以字母或数字开头")
    services, capacity = _i2v_pool(settings) if kind == "i2v" else ((settings.wan_s2v_base_url,), 1)
    if capacity > 1 and not request_key:
        raise ValueError("多路 I2V 生成必须提供唯一 request_key，例如 EP01-S001-v1；恢复原任务请查询 task_id")
    if len(prompt) > 6000:
        raise ValueError("视频提示词最多 6000 字符")
    options = VideoOptions.model_validate(parameters or {}).payload()
    reference = load_reference_images(settings, [image])[0]
    audio_media = None
    if kind == "s2v":
        source_kind, path, name = _source(settings, audio)
        if source_kind != "workspace" or Path(name).suffix.lower() not in AUDIO_SUFFIXES:
            raise ValueError("音频必须是当前会话 /workspace 内的 WAV、MP3、M4A、FLAC 或 OGG 文件")
        data = _read_workspace(settings, path, max_bytes=MAX_MEDIA_BYTES, label="音频")
        if not data:
            raise ValueError("音频文件不能为空")
        audio_media = (name, data, mimetypes.guess_type(name)[0] or "application/octet-stream")
    reserve_options = {}
    if request_key:
        fingerprint = dict(kind=kind, prompt=prompt, options=options,
                           image=hashlib.sha256(reference.content).hexdigest(),
                           audio=hashlib.sha256(audio_media[1]).hexdigest() if audio_media else None)
        reserve_options = dict(service_urls=services, concurrency=capacity, request_key=request_key,
                               request_hash=hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest())
    try:
        row, created = store.reserve(scope, kind, services[0], **reserve_options)
    except VideoCapacityError as exc:
        return dict(status="capacity_full", kind=kind, request_key=request_key,
                    concurrency_limit=exc.capacity, active_task_ids=exc.task_ids,
                    next_action="并发槽位已满，查询已有任务；槽位释放后使用同一 request_key 提交待办镜头。")
    if not created:
        return _public(row)
    submitting = False
    try:
        with VideoClient(row["base_url"]) as client:
            # Material bytes are read only from the authenticated conversation.
            # Data URIs avoid shared host paths, public uploads and credentialed URLs.
            conditions = [dict(type="image", role="reference",
                               uri=_material_uri(reference.content, reference.mime_type))]
            if audio_media:
                conditions.append(dict(type="audio", role="reference",
                                       uri=_material_uri(audio_media[1], audio_media[2])))
            payload = dict(options, prompt=prompt, conditions=conditions)
            submitting = True
            job = client.submit(payload)
    except Exception as exc:
        # A POST timeout/5xx/malformed success may have already queued work.
        # Reserve a durable 'unknown' record so later turns cannot resubmit it.
        uncertain = submitting and not (isinstance(exc, VideoHTTPError) and 400 <= exc.status < 500)
        error = str(exc) if isinstance(exc, (VideoHTTPError, ValueError)) else "视频服务网络连接失败"
        row = store.update(scope, row["task_id"], status="unknown" if uncertain else "failed",
                           details={"error": error})
        result = _public(row)
        if isinstance(exc, VideoHTTPError) and exc.status == 429:
            result["next_action"] = "服务队列已满，等待 10–30 秒后再提交。"
        return result
    try:
        row = store.update(scope, row["task_id"], status=job["status"], video_id=job["id"], details=_details(job))
    except Exception as exc:
        raise RuntimeError(f"视频已提交但记录更新失败：task_id={row['task_id']}，"
                           f"kind={kind}，video_id={job['id']}。禁止重提，请维护方恢复记录。") from exc
    return _public(row)


def _material_uri(content, mime):
    return f"data:{mime};base64," + base64.b64encode(content).decode("ascii")


def submit_image_video(image: str, prompt: str = "", parameters: VideoOptions | None = None,
                       request_key: str = "") -> dict:
    """用 MiniMax-H3 参考图片生成音视频，立即返回 task_id；必须由主 Agent 调用。

    image 为用户附件或 generate_image 返回的 /workspace 完整路径，也支持其真实文件链接。
    仅有文字时先用 generate_image 生成参考图，再调用本工具。参考图不保证作为首帧。
    默认 5 秒、短边 768、24 FPS、50 步，含生成音频；时长支持 4–15 秒。
    parameters 可调整 seconds、aspect_ratio、steps、seed、shift、audio_flow_shift。
    short_edge 目前固定 768；不支持旧 Wan 的 size、frame_num、num_clip、guidance_scale、negative_prompt 参数。
    多路服务必须为每个镜头版本提供唯一 request_key（如 EP01-S001-v1），同一标识重放复用原任务。
    已明确 failed 的尝试在修复问题后重试时，使用新版本标识（如 EP01-S001-v2）。
    并发按服务配置，当前建议两路；capacity_full 表示未提交，等待已有任务释放槽位后用同一标识续做。
    提交后先简短告知正在生成，再循环调用 get_video_status(task_id, wait_seconds=60)，
    完成后必须调用 download_video 交付；未完成时不要重复提交、虚构进度或声称文件已生成。
    """
    return _submit("i2v", image, prompt, None, parameters, request_key)


def submit_audio_video(image: str, audio: str, prompt: str = "", parameters: VideoOptions | None = None) -> dict:
    """用 MiniMax-H3 参考图片和已有音频生成音视频，立即返回 task_id；由主 Agent 调用。

    image 为 /workspace 图片路径或 generate_image 返回的文件链接；audio 必须为当前会话
    /workspace 内的音频路径。音频用于参考，不保证逐字复现或精确口型同步。
    没有音频时不能把文字当成音频，可改用 submit_image_video 生成带声音的视频。
    默认生成 5 秒，parameters.seconds 可设置 4–15 秒，不会自动覆盖整段音频。
    其他 parameters 与图生视频一致。提交后循环 get_video_status 等待，再 download_video 交付。
    queued/processing 均代表未完成；发生提交结果不确定时禁止自动重提。
    """
    return _submit("s2v", image, prompt, audio, parameters)


def get_video_status(task_id: str = "", wait_seconds: int = 60) -> dict:
    """查询当前会话视频任务；不传 task_id 列出最近任务，便于跨轮次恢复。

    task_id 使用提交工具返回的 wan_ 标识。wait_seconds 为 0–60，每 10 秒轮询；
    返回 queued/processing 后可继续等待同一个任务，超时不会取消生成，不能重新提交。
    completed 后调用 download_video；failed 则报告 error，勿无限重试。
    若工具调用预算将耗尽，告知任务仍在生成及 task_id，用户后续询问时继续查询。
    """
    settings, scope, store = _context()
    if not task_id:
        _, capacity = _i2v_pool(settings)
        return {"jobs": [_public(row) for row in store.list(scope)], "i2v_concurrency_limit": capacity}
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 60:
        raise ValueError("wait_seconds 必须为 0–60 的整数")
    row = store.get(scope, task_id)
    if not row.get("video_id") or row["status"] in {"failed", "completed"}:
        return _public(row)
    deadline = time.monotonic() + wait_seconds
    with VideoClient(row["base_url"]) as client:
        while True:
            try:
                job = client.get(row["video_id"])
            except (httpx.HTTPError, VideoHTTPError, ValueError):
                result = _public(row)
                result["query_error"] = "状态查询暂时失败，请稍后查询同一 task_id，禁止重新生成。"
                return result
            row = store.update(scope, task_id, status=job["status"], details=_details(job))
            remaining = deadline - time.monotonic()
            if job["status"] in {"completed", "failed"} or remaining <= 0:
                return _public(row)
            time.sleep(min(10, remaining))


def download_video(task_id: str) -> dict:
    """将已完成视频保存到当前会话沙箱 COS 的 generated/videos，返回 path 和播放、下载链接。

    task_id 为提交工具返回的 wan_ 标识。重复调用复用已交付文件；下载失败时仅重试此工具，
    不要重新生成。成功后前端自动展示视频，简短告知完成即可，勿输出内网服务链接。
    """
    settings, scope, store = _context()
    row = store.get(scope, task_id)
    if row.get("delivery"):
        return row["delivery"]
    if row["status"] != "completed":
        return _public(row)
    name = row["task_id"] + ".mp4"
    with TemporaryDirectory(prefix="wan-delivery-") as directory:
        path = Path(directory) / name
        with VideoClient(row["base_url"]) as client:
            client.download(row["video_id"], path, settings.video_max_download_bytes)
        # Deliver through the authenticated conversation's private COS mount.
        uploaded = GeneratedMediaStore(settings).upload(path, f"videos/{name}")
        delivery = dict(status="succeeded", request_id=task_id, files=[dict(
            id=task_id, **uploaded,
            **(row.get("details", {}).get("result") or {}))])
    store.update(scope, task_id, status="completed", delivery=delivery)
    return delivery
