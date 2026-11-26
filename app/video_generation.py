"""Wan HTTP tools: submit once, resume polling, and deliver MP4 through COS."""

import mimetypes
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import time
import httpx
from pydantic import BaseModel, ConfigDict, Field

from app.config import get_settings
from app.image_references import _read_workspace, _source, load_reference_images
from app.sandbox.delivery import mounted_storage
from app.sandbox.generated import GeneratedMediaStore
from app.sandbox.backend import execution_scope
from app.video_store import VideoJobStore


MODELS = {"i2v": "Wan2.2-I2V-A14B", "s2v": "Wan2.2-S2V-14B"}
SIZES = {"832x480", "480x832", "1280x720", "720x1280"}
AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".flac", ".ogg"}
MAX_MEDIA_BYTES = 64 * 1024 * 1024


class VideoOptions(BaseModel):
    """Wan parameters; frame_num defaults to 81 for I2V and 80 for S2V."""

    model_config = ConfigDict(extra="forbid")
    size: str = "832x480"
    frame_num: int | None = Field(default=None, ge=16, le=161, strict=True)
    steps: int = Field(default=40, ge=2, le=80, strict=True)
    seed: int = Field(default=42, ge=0, le=9223372036854775807, strict=True)
    negative_prompt: str = Field(default="", max_length=6000)
    guidance_scale: float | None = Field(default=None, ge=1, le=10)
    shift: float | None = Field(default=None, ge=0.1, le=20)
    num_clip: int | None = Field(default=None, ge=1, le=12, strict=True)

    def payload(self, kind):
        sizes = SIZES | ({"1024x704", "704x1024", "1280x704", "704x1280"} if kind == "s2v" else set())
        if self.size not in sizes:
            raise ValueError("不支持的视频尺寸，可选：" + ", ".join(sorted(sizes)))
        frames = self.frame_num if self.frame_num is not None else (81 if kind == "i2v" else 80)
        if kind == "i2v" and (frames % 4 != 1 or not 17 <= frames <= 161):
            raise ValueError("图生视频 frame_num 必须为 17–161 范围内的 4n+1")
        if kind == "s2v" and (frames % 4 or not 16 <= frames <= 160):
            raise ValueError("音频驱动视频 frame_num 必须为 16–160 范围内的 4n")
        if kind == "i2v" and self.num_clip is not None:
            raise ValueError("num_clip 仅用于音频驱动视频")
        return dict(self.model_dump(exclude_none=True), frame_num=frames)


class WanHTTPError(RuntimeError):
    def __init__(self, status, detail):
        self.status = status
        super().__init__(f"Wan HTTP {status}：{detail}")


class WanClient:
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
                detail = response.json().get("detail", "服务返回异常")
            except (ValueError, AttributeError):
                detail = "服务返回异常"
            raise WanHTTPError(response.status_code, str(detail)[:1500])
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Wan 响应不是 JSON 对象")
        return data

    def upload(self, name, content, mime):
        data = self._json(self.http.post("v1/files", files={"file": (name, content, mime)}))
        if not isinstance(data.get("id"), str) or not data["id"].startswith("file_"):
            raise ValueError("Wan 上传接口未返回文件 ID")
        return data["id"]

    def submit(self, payload):
        job = self._json(self.http.post("v1/videos", json=payload), expected=202)
        _validate_job(job)
        return job

    def get(self, video_id):
        _video_id(video_id)
        job = self._json(self.http.get(f"v1/videos/{video_id}", timeout=httpx.Timeout(30, connect=10)))
        _validate_job(job)
        if job["id"] != video_id:
            raise ValueError("Wan 查询返回了不匹配的任务 ID")
        return job

    def download(self, video_id, path, limit):
        _video_id(video_id)
        with self.http.stream("GET", f"v1/videos/{video_id}/content") as response:
            if response.status_code != 200:
                response.read()
                self._json(response)
            if response.headers.get("content-type", "").split(";")[0].strip() != "video/mp4":
                raise ValueError("Wan 下载接口未返回 MP4")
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
    if not isinstance(value, str) or not re.fullmatch(r"video_[A-Za-z0-9_-]+", value):
        raise ValueError("Wan 视频任务 ID 无效")


def _validate_job(job):
    _video_id(job.get("id"))
    if job.get("status") not in {"queued", "processing", "completed", "failed"}:
        raise ValueError("Wan 返回未知任务状态")


def _context():
    settings = get_settings()
    if not settings.video_generation_enabled:
        raise ValueError("视频生成尚未启用")
    scope = execution_scope()  # Authenticated main-agent context, never model-supplied IDs.
    mounted_storage(settings)
    return settings, scope, VideoJobStore()


def _public(row):
    result = {key: row.get(key) for key in ("task_id", "kind", "video_id", "status")}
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
    return {key: job[key] for key in ("model", "seed", "result", "error", "elapsed_seconds") if key in job}


def _submit(kind, image, prompt, audio, parameters):
    settings, scope, store = _context()
    if len(prompt) > 6000:
        raise ValueError("视频提示词最多 6000 字符")
    options = VideoOptions.model_validate(parameters or {}).payload(kind)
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
    base_url = settings.wan_i2v_base_url if kind == "i2v" else settings.wan_s2v_base_url
    row, created = store.reserve(scope, kind, base_url)
    if not created:
        return _public(row)
    submitting = False
    try:
        with WanClient(row["base_url"]) as client:
            payload = dict(options, model=MODELS[kind], prompt=prompt,
                           image=client.upload(reference.file_name, reference.content, reference.mime_type))
            if audio_media:
                payload["audio"] = client.upload(*audio_media)
            submitting = True
            job = client.submit(payload)
    except Exception as exc:
        # A POST timeout/5xx/malformed success may have already queued work.
        # Reserve a durable 'unknown' record so later turns cannot resubmit it.
        uncertain = submitting and not (isinstance(exc, WanHTTPError) and 400 <= exc.status < 500)
        error = str(exc) if isinstance(exc, (WanHTTPError, ValueError)) else "视频服务网络连接失败"
        row = store.update(scope, row["task_id"], status="unknown" if uncertain else "failed",
                           details={"error": error})
        result = _public(row)
        if isinstance(exc, WanHTTPError) and exc.status == 429:
            result["next_action"] = "服务队列已满，等待 10–30 秒后再提交。"
        return result
    try:
        row = store.update(scope, row["task_id"], status=job["status"], video_id=job["id"], details=_details(job))
    except Exception as exc:
        raise RuntimeError(f"视频已提交但记录更新失败：task_id={row['task_id']}，"
                           f"kind={kind}，video_id={job['id']}。禁止重提，请维护方恢复记录。") from exc
    return _public(row)


def submit_image_video(image: str, prompt: str = "", parameters: VideoOptions | None = None) -> dict:
    """用 Wan 图生视频，立即返回 task_id；必须由主 Agent 调用。

    image 为用户附件或 generate_image 返回的 /workspace 完整路径，也支持其真实文件链接。
    仅有文字时先用 generate_image 生成首帧，再调用本工具。默认 81 帧、16 FPS，约 5 秒。
    parameters 可调整 size、frame_num、steps、seed、negative_prompt、guidance_scale、shift。
    提交后先简短告知正在生成，再循环调用 get_video_status(task_id, wait_seconds=60)，
    完成后必须调用 download_video 交付；未完成时不要重复提交、虚构进度或声称文件已生成。
    """
    return _submit("i2v", image, prompt, None, parameters)


def submit_audio_video(image: str, audio: str, prompt: str = "", parameters: VideoOptions | None = None) -> dict:
    """用 Wan 让图片中的人物随已有音频说话或唱歌，立即返回 task_id；由主 Agent 调用。

    image 为 /workspace 图片路径或 generate_image 返回的文件链接；audio 必须为当前会话
    /workspace 内的音频路径，最长 60 秒。没有音频时请用户提供，不能把文字当成音频。
    默认每段 80 帧；要覆盖整段音频应省略 parameters.num_clip，预览一段才设 num_clip=1。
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
    _, scope, store = _context()
    if not task_id:
        return {"jobs": [_public(row) for row in store.list(scope)]}
    if type(wait_seconds) is not int or not 0 <= wait_seconds <= 60:
        raise ValueError("wait_seconds 必须为 0–60 的整数")
    row = store.get(scope, task_id)
    if not row.get("video_id") or row["status"] in {"failed", "completed"}:
        return _public(row)
    deadline = time.monotonic() + wait_seconds
    with WanClient(row["base_url"]) as client:
        while True:
            try:
                job = client.get(row["video_id"])
            except (httpx.HTTPError, WanHTTPError, ValueError):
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
        with WanClient(row["base_url"]) as client:
            client.download(row["video_id"], path, settings.video_max_download_bytes)
        # Persist the actual final dimensions and frame count from the service.
        uploaded = GeneratedMediaStore(settings).upload(path, f"videos/{name}")
        delivery = dict(status="succeeded", request_id=task_id, files=[dict(
            id=task_id, **uploaded,
            **(row.get("details", {}).get("result") or {}))])
    store.update(scope, task_id, status="completed", delivery=delivery)
    return delivery
