"""Provider-backed image generation and COS delivery for the agent tool."""

from __future__ import annotations

import tempfile
import uuid
from base64 import b64decode
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from app.config import Settings
from app.object_storage import upload_file


class ImageGenerationError(RuntimeError):
    """A safe, user-facing error raised by the image generation tool."""


@dataclass(frozen=True)
class GeneratedImage:
    suffix: str
    source_url: str | None = None
    content: bytes | None = None


@dataclass(frozen=True)
class ReferenceImage:
    file_name: str
    mime_type: str
    content: bytes


class ImageGenerationService:
    def __init__(self, settings: Settings, *, media_store=None):
        self.settings = settings
        self.media_store = media_store

    def generate_and_upload(
        self,
        prompt: str,
        *,
        size: str | None = None,
        aspect_ratio: str | None = None,
        quality: str | None = None,
        n: int = 1,
        output_format: str | None = None,
        output_compression: int | None = None,
        background: str | None = None,
        watermark: bool | None = None,
        reference_images: list[ReferenceImage] | None = None,
    ) -> dict[str, Any]:
        prompt = prompt.strip()
        if not prompt:
            raise ValueError("生图提示词不能为空")
        self._validate_settings()
        if size and aspect_ratio:
            raise ValueError("size 和 aspect_ratio 不能同时指定")
        selected_size = size or self._size_for_aspect_ratio(aspect_ratio)
        if selected_size is None and reference_images:
            # The deployed edit service requires an explicit target size.
            selected_size = self.settings.image_default_size
        if selected_size is not None and selected_size not in self.settings.image_allowed_sizes:
            allowed = ", ".join(self.settings.image_allowed_sizes)
            raise ValueError(f"不支持的图片尺寸：{selected_size}；可选值：{allowed}")
        selected_quality = self._validate_choice(
            quality, "quality", {"low", "medium", "high", "xhigh", "max", "auto"}
        )
        selected_count = self._validate_count(n, maximum=10)
        selected_output_format = self._validate_choice(
            output_format, "output_format", {"png", "jpeg", "webp"}
        )
        selected_background = self._validate_choice(
            background, "background", {"auto", "opaque", "transparent"}
        )
        self._validate_compression(output_compression, selected_output_format)
        selected_watermark = (
            self.settings.image_default_watermark if watermark is None else watermark
        )

        reference_options = {"reference_images": reference_images} if reference_images else {}
        generated_images = self._generate_images(
            prompt,
            selected_size,
            quality=selected_quality,
            n=selected_count,
            output_format=selected_output_format,
            output_compression=output_compression,
            background=selected_background,
            watermark=selected_watermark,
            **reference_options,
        )
        request_id = f"img_{uuid.uuid4().hex}"
        images = self._upload_generated_images(
            request_id, generated_images, selected_watermark
        )

        result = {
            "request_id": request_id,
            "status": "succeeded",
            "images": images,
            "provider": {
                "model": self.settings.image_model,
            },
            "parameters": {
                "size": selected_size,
                "aspect_ratio": aspect_ratio.strip() if aspect_ratio else None,
                "quality": selected_quality,
                "n": selected_count,
                "output_format": selected_output_format or self._output_suffix().lstrip("."),
                "output_compression": output_compression,
                "background": selected_background,
            },
        }
        if reference_images:
            result["parameters"].update(mode="image_to_image", reference_image_count=len(reference_images))
        return result

    def _validate_settings(self) -> None:
        if not self.settings.image_generation_enabled:
            raise ImageGenerationError("生图功能未启用，请设置 IMAGE_GENERATION_ENABLED=true")
        if getattr(self.settings, "sandbox_enabled", False) or self.media_store is not None:
            if not self.settings.image_api_key:
                raise ImageGenerationError("缺少配置：IMAGE_API_KEY")
            if self.media_store is None:
                from app.sandbox.generated import GeneratedMediaStore
                self.media_store = GeneratedMediaStore(self.settings)
            return
        for name, value in (
            ("IMAGE_API_KEY", self.settings.image_api_key),
            ("COS_SECRET_ID", self.settings.cos_secret_id),
            ("COS_SECRET_KEY", self.settings.cos_secret_key),
            ("COS_BUCKET", self.settings.cos_bucket),
        ):
            if not value:
                raise ImageGenerationError(f"缺少配置：{name}")

    def _size_for_aspect_ratio(self, aspect_ratio: str | None) -> str | None:
        if aspect_ratio is None:
            return None
        normalized = aspect_ratio.strip()
        size = self.settings.image_aspect_ratio_sizes.get(normalized)
        if not size:
            allowed = ", ".join(self.settings.image_aspect_ratio_sizes)
            raise ValueError(f"不支持的图片画幅：{normalized}；可选值：{allowed}")
        return size

    @staticmethod
    def _validate_choice(value: str | None, name: str, allowed: set[str]) -> str | None:
        if value is None:
            return None
        normalized = value.strip().lower()
        if normalized not in allowed:
            raise ValueError(f"不支持的 {name}：{value}；可选值：{', '.join(sorted(allowed))}")
        return normalized

    @staticmethod
    def _validate_count(n: int, *, maximum: int) -> int:
        if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= maximum:
            raise ValueError(f"n 必须是 1 到 {maximum} 之间的整数")
        return n

    @staticmethod
    def _validate_compression(output_compression: int | None, output_format: str | None) -> None:
        if output_compression is None:
            return
        if isinstance(output_compression, bool) or not isinstance(output_compression, int) or not 0 <= output_compression <= 100:
            raise ValueError("output_compression 必须是 0 到 100 之间的整数")
        if output_format not in {"jpeg", "webp"}:
            raise ValueError("output_compression 仅支持 output_format 为 jpeg 或 webp")

    def _generate_images(
        self,
        prompt: str,
        size: str | None,
        *,
        quality: str | None,
        n: int,
        output_format: str | None,
        output_compression: int | None,
        background: str | None,
        watermark: bool,
        reference_images: list[ReferenceImage] | None = None,
    ) -> list[GeneratedImage]:
        try:
            from openai import OpenAI

            client = OpenAI(
                base_url=self.settings.image_api_base_url,
                api_key=self.settings.image_api_key,
                timeout=getattr(self.settings, "image_request_timeout_seconds", 600),
                max_retries=0,
            )
            request_options: dict[str, Any] = {
                "model": self.settings.image_model,
                "prompt": prompt,
            }
            if size is not None:
                request_options["size"] = size
            if n != 1:
                request_options["n"] = n
            if quality:
                request_options["quality"] = quality
            if output_format:
                request_options["output_format"] = output_format
            if output_compression is not None:
                request_options["output_compression"] = output_compression
            if background:
                request_options["background"] = background
            if self.settings.image_response_format:
                request_options["response_format"] = self.settings.image_response_format
            extra_body: dict[str, Any] = {}
            if self.settings.image_watermark_field:
                extra_body[self.settings.image_watermark_field] = watermark
            if extra_body:
                request_options["extra_body"] = extra_body
            if reference_images:
                # Multipart bytes work with the deployed OpenAI-compatible
                # MiniMax/SGLang edit endpoint; private COS links need not leave us.
                request_options["image"] = [(image.file_name, image.content, image.mime_type)
                                            for image in reference_images]
                response = client.images.edit(**request_options)
            else:
                response = client.images.generate(**request_options)
            response_images = response.data or []
        except Exception as exc:
            if reference_images:
                status = getattr(exc, "status_code", None)
                detail = f"（HTTP {status}）" if isinstance(status, int) else ""
                raise ImageGenerationError(f"参考图生图请求失败{detail}，请检查编辑接口支持和服务状态；未自动重试") from None
            raise ImageGenerationError("生图服务请求失败") from exc
        images: list[GeneratedImage] = []
        for image in response_images:
            source_url = getattr(image, "url", None)
            if source_url:
                images.append(GeneratedImage(suffix=self._suffix_from_url(source_url), source_url=source_url))
                continue
            image_base64 = getattr(image, "b64_json", None)
            if image_base64:
                try:
                    content = b64decode(image_base64, validate=True)
                except (ValueError, TypeError) as exc:
                    raise ImageGenerationError("生图服务返回了无效的图片内容") from exc
                suffix = f".{output_format}" if output_format else self._output_suffix()
                images.append(GeneratedImage(suffix=suffix, content=content))
        if not images:
            raise ImageGenerationError("生图服务没有返回图片内容")
        return images

    def _upload_generated_images(
        self,
        request_id: str,
        generated_images: list[GeneratedImage],
        watermark: bool,
    ) -> list[dict[str, Any]]:
        images: list[dict[str, Any]] = []
        with tempfile.TemporaryDirectory(prefix="image-generation-") as temp_dir:
            for index, generated_image in enumerate(generated_images, start=1):
                local_file = Path(temp_dir) / f"generated-{index}{generated_image.suffix}"
                if generated_image.content is not None:
                    local_file.write_bytes(generated_image.content)
                elif generated_image.source_url:
                    self._download(generated_image.source_url, local_file)
                else:  # pragma: no cover - protected by _generate_images
                    raise ImageGenerationError("生图服务没有返回图片内容")
                uploaded = self._upload(local_file, self._object_key(request_id, index, generated_image.suffix))
                images.append(
                    {
                        "id": f"{request_id}_{index}",
                        **uploaded,
                        "watermark_requested": watermark,
                        # Watermark is a configured extension; standard OpenAI
                        # Images does not report whether it was applied.
                        "watermark_applied": watermark if self.settings.image_watermark_field else None,
                    }
                )
        return images

    def _download(self, source_url: str, destination: Path) -> None:
        try:
            # Some OpenAI-compatible local services return /v1/images/.../content.
            # Resolve against the configured provider, never the browser origin.
            parsed = urlsplit(source_url)
            if not parsed.scheme:
                if parsed.netloc:
                    raise ValueError("Protocol-relative output URL")
                source_url = urljoin(self.settings.image_api_base_url.rstrip("/") + "/", source_url)
                parsed = urlsplit(source_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
                raise ValueError("Invalid provider output URL")
            request = Request(source_url, headers={"User-Agent": "DeepAgent image tool/1.0"})
            with urlopen(request, timeout=self.settings.image_download_timeout_seconds) as response:
                with destination.open("wb") as output:
                    while chunk := response.read(1024 * 1024):
                        output.write(chunk)
        except Exception as exc:
            raise ImageGenerationError("生成的图片下载失败") from exc

    def _upload(self, local_file: Path, object_key: str) -> dict[str, str]:
        try:
            if self.media_store is not None:
                return self.media_store.upload(local_file, object_key)
            return upload_file(self.settings, local_file, object_key)
        except Exception as exc:
            raise ImageGenerationError("生成的图片上传失败") from exc

    def _object_key(self, request_id: str, index: int, suffix: str) -> str:
        name = f"generated-{index}{suffix}"
        if self.media_store is not None:
            return f"images/{request_id}/{name}"
        prefix = self.settings.image_upload_prefix.strip("/")
        return f"{prefix}/{request_id}/{name}" if prefix else f"{request_id}/{name}"

    @staticmethod
    def _suffix_from_url(source_url: str) -> str:
        suffix = Path(source_url.split("?", maxsplit=1)[0]).suffix.lower()
        return suffix if suffix in {".png", ".jpg", ".jpeg", ".webp"} else ".png"

    def _output_suffix(self) -> str:
        suffix = self.settings.image_output_extension.strip().lower().lstrip(".")
        if suffix not in {"png", "jpg", "jpeg", "webp"}:
            raise ImageGenerationError("IMAGE_OUTPUT_EXTENSION 必须是 png、jpg、jpeg 或 webp")
        return f".{suffix}"
